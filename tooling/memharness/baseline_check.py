"""基线流程回归：复刻 exercise/probes.py 的关键断言，跑 fold 真实模块。

覆盖重试/冲突、撤回、跨分钟移动、追平后核验、流重投只增计数不动桶，
确保新增合并能力没有破坏既有修订与读源语义。
"""
import json
import sys
import threading
import time
from uuid import uuid4

sys.path.insert(0, '/workspace')
sys.path.insert(0, '/workspace/tooling/memharness')

import fakeredis

import harness
from fold.api import API
from fold import shared
from fold.errors import Reject
from fold.publisher import publish
from fold.calculator import calculate

START = 1_767_225_600
stores = harness.install()
bus = fakeredis.FakeRedis(decode_responses=True)
shared.message_bus = lambda: bus
api = API(stores)
stop = threading.Event()


def pump():
    while not stop.is_set():
        publish(stores, bus)
        calculate(stores, bus)
        time.sleep(0.004)


t = threading.Thread(target=pump, daemon=True)
t.start()


class FakeHTTP:
    def __init__(self, body=None, command='GET'):
        self._body, self.command, self.sent = body, command, None

    def content(self):
        return self._body

    def send(self, status, data, kind=None):
        self.sent = (status, data)


def call(path, body=None, code=200, **params):
    http = FakeHTTP(None if body is None else dict(body),
                    'POST' if body is not None else 'GET')
    try:
        api.handle(http, path, {k: str(v) for k, v in params.items()})
    except Reject as exc:
        http.sent = (exc.status, exc.body)
    status, data = http.sent
    assert status == code, f'{path} expected {code} got {status}: {data}'
    return data


def sample(key, rev, area, offset, units):
    return dict(sample=key, token=f'{key}.{rev}', expect=rev, area=area,
                second=START + offset, units=units)


def wait(water):
    end = time.monotonic() + 8
    while time.monotonic() < end:
        if stores.rollup.db.applied_cursor['water'] >= water:
            return
        time.sleep(0.01)
    raise RuntimeError('not caught up')


def inspect(lane, **point):
    p = dict(start=START, end=START + 480, lane=lane, **point)
    return call('/v1/inspect', **p)


prefix = 'scope-' + uuid4().hex[:9]
first = sample(prefix, 0, prefix, 59, 11)
moved = sample(prefix, 1, prefix, 60, -4)
removed = sample(prefix, 2, prefix, 60, None)

before = call('/v1/revisions', first, code=201)
retry = call('/v1/revisions', first)
stale = call('/v1/revisions', dict(first, token=f'{prefix}.stale'), code=409)
reuse = call('/v1/revisions', dict(first, units=90), code=409)
assert retry == dict(before, replay=True)
assert stale['code'] == 'stale_revision' and reuse['code'] == 'token_reused'
wait(before['seq'])

correction = call('/v1/revisions', moved, code=201)
end = call('/v1/revisions', removed, code=201)
wait(end['seq'])

for stage, water, units in [('receive', before['seq'], 11),
                            ('move', correction['seq'], -4),
                            ('withdraw', end['seq'], None)]:
    src = inspect('journal', at=water)['buckets']
    rol = inspect('rollup', at=water)['buckets']
    assert src == rol
    assert [r['total'] for r in rol] == ([] if units is None else [units]), (stage, rol)

healed = call('/v1/proofs', {'at': end['seq']}, code=201)
assert healed['passed'], healed
versions = call('/v1/revisions', sample=prefix)['rows']
assert [item['seq'] for item in versions] == [before['seq'], correction['seq'], end['seq']]

# 流重投：计数增加，桶不变
dup = stores.rollup.db.applied_cursor['duplicates']
from fold.publisher import events
with stores.journal.connection() as db:
    evs = events(db, end['seq'] - 1, 5)
target = next(e for e in evs if e['seq'] == end['seq'])
bus.xadd(shared.STREAM, {'event': json.dumps(target, separators=(',', ':'))})
deadline = time.monotonic() + 5
while time.monotonic() < deadline and stores.rollup.db.applied_cursor['duplicates'] <= dup:
    calculate(stores, bus)
    time.sleep(0.02)
assert stores.rollup.db.applied_cursor['duplicates'] > dup
assert inspect('rollup', at=end['seq'])['buckets'] == []

# 合并能力与修订共存：合并后历史修订仍可逐版本查回
p2, s2 = prefix + '-p', prefix + '-s'
call('/v1/revisions', sample(p2, 0, prefix, 70, 5), code=201)
call('/v1/revisions', sample(s2, 0, prefix, 71, 7), code=201)
mreceipt = call('/v1/merges', dict(token=f'{prefix}.merge', primary=p2, secondary=s2,
                                   primary_rev=1, secondary_rev=1,
                                   area=prefix, second=START + 72, units=9), code=201)
wait(mreceipt['seq'])
assert inspect('journal', at=mreceipt['seq'])['buckets'] == inspect('rollup', at=mreceipt['seq'])['buckets']
hist = call('/v1/revisions', sample=s2)['rows']
assert len(hist) == 1 and hist[0]['sample'] == s2
frozen = call('/v1/revisions', sample(s2, 1, prefix, 71, 1), code=409)
assert frozen['code'] == 'sample_frozen'

stop.set()
t.join(2)
print(json.dumps(dict(retry=retry['replay'], stale=stale['code'], reuse=reuse['code'],
                      proof=healed['passed'], duplicates=stores.rollup.db.applied_cursor['duplicates'],
                      merge=mreceipt['seq']), ensure_ascii=False))
print('BASELINE REGRESSION PASSED')
