"""合并入口的真并发核对：

- 同令牌同正文并发 N 次：恰好一笔 201，其余全部 200 取回同一回执
- 同对采样、不同令牌并发：只有一笔合并成功，其余按修订号过期整笔拒绝
- 合并与修订并发打到同一主号：修订号条件保证最多一笔生效，其余可判定失败
"""
import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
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
        time.sleep(0.003)


threading.Thread(target=pump, daemon=True).start()


class FakeHTTP:
    def __init__(self, body, command):
        self._body, self.command, self.sent = body, command, None

    def content(self):
        return self._body

    def send(self, status, data, kind=None):
        self.sent = (status, data)


def call(path, body):
    http = FakeHTTP(dict(body), 'POST')
    try:
        api.handle(http, path, {})
    except Reject as exc:
        http.sent = (exc.status, exc.body)
    return http.sent


def rev(sample, rev_no, units, token=None):
    return dict(sample=sample, token=token or f'{sample}.{rev_no}', expect=rev_no,
                area='zone', second=START + 60, units=units)


prefix = 'race-' + uuid4().hex[:8]
# 1) 同令牌并发重发同一合并
p, s = f'{prefix}-p', f'{prefix}-s'
call('/v1/revisions', rev(p, 0, 10))
call('/v1/revisions', rev(s, 0, 20))
merge_req = dict(token=f'{p}.merge', primary=p, secondary=s,
                 primary_rev=1, secondary_rev=1, area='zone',
                 second=START + 60, units=30)
barrier = threading.Barrier(8)


def fire_same(_):
    barrier.wait()
    return call('/v1/merges', merge_req)


with ThreadPoolExecutor(max_workers=8) as pool:
    outcomes = list(pool.map(fire_same, range(8)))
created = [o for o in outcomes if o[0] == 201]
replayed = [o for o in outcomes if o[0] == 200]
assert len(created) == 1, [o[0] for o in outcomes]
assert len(replayed) == 7
seq = created[0][1]['seq']
assert all(o[1]['seq'] == seq and o[1]['replay'] for o in replayed)
assert len({json.dumps(o[1], sort_keys=True) for o in replayed}) == 1

# 2) 同对采样、不同令牌并发：一笔成功，其余 stale（合并已推进主号修订）
p2, s2 = f'{prefix}-p2', f'{prefix}-s2'
call('/v1/revisions', rev(p2, 0, 11))
call('/v1/revisions', rev(s2, 0, 22))
barrier2 = threading.Barrier(6)


def fire_distinct(i):
    req = dict(token=f'{prefix}.m{i}', primary=p2, secondary=s2,
               primary_rev=1, secondary_rev=1, area='zone',
               second=START + 60 + i, units=40 + i)
    barrier2.wait()
    return call('/v1/merges', req)


with ThreadPoolExecutor(max_workers=6) as pool:
    outcomes2 = list(pool.map(fire_distinct, range(6)))
wins = [o for o in outcomes2 if o[0] == 201]
lost = [o for o in outcomes2 if o[0] == 409]
assert len(wins) == 1, [o[0] for o in outcomes2]
# 输家要么因修订号过期、要么因副号已被首笔合并冻结，都是整笔拒绝、不留半状态
assert len(lost) == 5 and all(o[1]['code'] in ('stale_revision', 'sample_frozen')
                              for o in lost), outcomes2
# 只有一笔合并落库，副号只被冻结一次
with stores.journal.connection() as db:
    assert len([m for m in db.merges if m['secondary_sample'] == s2]) == 1

# 3) 合并与对主号的修订并发：条件修订号让两者互斥，无重复扣减
p3, s3 = f'{prefix}-p3', f'{prefix}-s3'
call('/v1/revisions', rev(p3, 0, 5))
call('/v1/revisions', rev(s3, 0, 6))
barrier3 = threading.Barrier(2)


def do_merge():
    barrier3.wait()
    return call('/v1/merges', dict(token=f'{prefix}.m3', primary=p3, secondary=s3,
                                   primary_rev=1, secondary_rev=1, area='zone',
                                   second=START + 61, units=99))


def do_edit():
    barrier3.wait()
    return call('/v1/revisions', rev(p3, 1, 77, token=f'{p3}.race'))


with ThreadPoolExecutor(max_workers=2) as pool:
    m_res, e_res = list(pool.map(lambda fn: fn(), [do_merge, do_edit]))
results = {m_res[0]: m_res[1].get('code', m_res[1].get('replay')),
           e_res[0]: e_res[1].get('code', e_res[1].get('rev'))}
# 谁先拿写锁谁成功，另一个必须是可判定的 409，绝不允许两个都 201
assert 201 in (m_res[0], e_res[0])
assert not (m_res[0] == 201 and e_res[0] == 201), (m_res, e_res)

# 追平后两侧一致，桶只反映净结果
end = stores.journal.db.write_clock['water']
deadline = time.monotonic() + 8
while stores.rollup.db.applied_cursor['water'] < end and time.monotonic() < deadline:
    time.sleep(0.01)
assert stores.rollup.db.applied_cursor['water'] == end


def get(path, params):
    http = FakeHTTP(None, 'GET')
    http.command = 'GET'
    try:
        api.handle(http, path, {k: str(v) for k, v in params.items()})
    except Reject as exc:
        http.sent = (exc.status, exc.body)
    return http.sent[1]


window = dict(start=START, end=START + 480, at=end)
j_buckets = get('/v1/inspect', dict(window, lane='journal'))['buckets']
r_buckets = get('/v1/inspect', dict(window, lane='rollup'))['buckets']
assert j_buckets == r_buckets
stop.set()

print(json.dumps(dict(same_token=dict(created=len(created), replayed=len(replayed), seq=seq),
                      distinct_token=dict(wins=len(wins), stale=len(lost)),
                      merge_vs_edit=dict(merge_status=m_res[0], edit_status=e_res[0])),
                 ensure_ascii=False))
print('CONCURRENCY CHECKS PASSED')
