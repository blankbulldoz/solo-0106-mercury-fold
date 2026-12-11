"""合并重复采样全流程演练（本地内存版，调用 fold 真实模块）。

生产环境使用两台 PostgreSQL 与 Redis；本沙箱无这些进程，因此用 tooling/memharness
的内存连接池与 fakeredis Streams，让 fold.api / fold.publisher / fold.calculator
原封不动地跑起来。覆盖：
- 八路背景写入下至少 12 次合并（同桶 / 跨桶跨区 / 竞争拒绝 / 链式）
- 任意回执水位只呈现合并前或合并后的完整桶，两侧一致
- 副号合并水位起冻结：新修订 409，原请求重发仍取原回执
- 另一操作员先改任一号码 -> 整次合并拒绝（stale_revision），水位不前进
- 主号结果落到另一区或下一分钟
- 普通首写 P99 <= 350ms
- 正切/回切后各重发一笔合并，核对合并身份与历史桶，无重复扣减/补记
"""
import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from math import ceil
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


class FakeHTTP:
    def __init__(self, body=None, command='GET'):
        self._body = body
        self.command = command
        self.sent = None

    def content(self):
        return self._body

    def send(self, status, data, kind=None):
        self.sent = (status, data)


def call(path, body=None, code=200, **params):
    http = FakeHTTP(None if body is None else dict(body),
                    command='POST' if body is not None else 'GET')
    try:
        api.handle(http, path, {k: str(v) for k, v in params.items()})
    except Reject as exc:  # 与 fold.httpwire.Handler 一致地序列化拒绝
        http.sent = (exc.status, exc.body)
    status, data = http.sent
    assert status == code, f'{path} expected {code} got {status}: {data}'
    return data


def rev_body(sample, rev, area, second, units, token=None):
    return dict(sample=sample, token=token or f'{sample}.{rev}', expect=rev,
                area=area, second=second, units=units)


def merge_body(primary, secondary, pr, sr, area, second, units, token=None):
    return dict(token=token or f'merge-{primary}-{secondary}-{uuid4().hex[:6]}',
                primary=primary, secondary=secondary,
                primary_rev=pr, secondary_rev=sr,
                area=area, second=second, units=units)


def inspect(lane, water=None, area=None):
    params = dict(start=START, end=START + 600, lane=lane)
    if water is not None:
        params['at'] = water
    if area:
        params['area'] = area
    return call('/v1/inspect', **params)['buckets']


def both_sides(water, area=None):
    j = inspect('journal', water, area)
    r = inspect('rollup', water, area)
    assert j == r, f'两侧桶不一致 @ {water}: {j} != {r}'
    return j


def wait_applied(water, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with stores.rollup.connection() as db:
            if db.applied_cursor['water'] >= water:
                return
        time.sleep(0.01)
    raise RuntimeError('rollup 未追平')


# ---------- 后台发放与滚算线程 ----------
stop = threading.Event()


def pump():
    while not stop.is_set():
        try:
            publish(stores, bus)
            calculate(stores, bus)
        except Exception as exc:
            print('pump error:', exc)
        time.sleep(0.004)


pump_threads = [threading.Thread(target=pump, daemon=True) for _ in range(1)]
for t in pump_threads:
    t.start()

results = {'merges': [], 'contention': [], 'snapshot_checks': 0, 'resends': []}
PREFIX = 'band-' + uuid4().hex[:8]
write_latencies = []
writer_stop = threading.Event()


# ---------- 八路背景写入 ----------
def writer(worker):
    i = 0
    while not writer_stop.is_set():
        name = f'{PREFIX}-w{worker}-{i}'
        area = f'{PREFIX}-low' if i % 2 == 0 else f'{PREFIX}-high'
        second = START + 60 + (i % 6) * 60 + worker
        units = (i % 9) - 4
        body = rev_body(name, 0, area, second, units)
        t0 = time.monotonic()
        receipt = call('/v1/revisions', body, code=201)
        write_latencies.append((time.monotonic() - t0) * 1000)
        again = call('/v1/revisions', body)
        assert again == dict(receipt, replay=True)
        i += 1
        time.sleep(0.012)


def state_of(name):
    with stores.journal.connection() as db:
        rows = db.rev_by_sample.get(name, [])
        rev = rows[-1] if rows else None
        merge_rows = db.merge_primary.get(name, [])
        merge = merge_rows[-1] if merge_rows else None
        if merge and (rev is None or merge['seq'] > rev['seq']):
            return merge['area'], merge['second'], merge['primary_rev']
        return rev['area'], rev['second'], rev['rev']


def make_pair(idx, same_bucket):
    p, s = f'{PREFIX}-p{idx}', f'{PREFIX}-s{idx}'
    if same_bucket:
        pa = sa = f'{PREFIX}-zoneA'
        psec, ssec = START + 125, START + 129
    else:
        pa, sa = f'{PREFIX}-zoneA', f'{PREFIX}-zoneB'
        psec, ssec = START + 180 + idx, START + 240 + idx
    r1 = call('/v1/revisions', rev_body(p, 0, pa, psec, 10 + idx), code=201)
    r2 = call('/v1/revisions', rev_body(s, 0, sa, ssec, 20 + idx), code=201)
    # 副号再做一笔修订，确保核对的是真实修订号
    up = call('/v1/revisions', rev_body(s, 1, sa, ssec, 30 + idx, token=f'{s}.1'), code=201)
    wait_applied(up['seq'])
    return p, s, r1, up


def do_merge(idx, same_bucket, cross_area=None, withdraw=False):
    p, s, r1, up = make_pair(idx, same_bucket)
    p_area, p_sec, p_rev = state_of(p)
    pre_water = stores.journal.db.write_clock['water']
    wait_applied(pre_water)
    both_sides(pre_water)  # 合并前两侧一致
    target_area = cross_area or p_area
    target_second = (p_sec + 60) if (not same_bucket and idx % 2 == 0) else p_sec
    keep = None if withdraw else 50 + idx
    body = merge_body(p, s, p_rev, up['rev'], target_area, target_second, keep)
    t0 = time.monotonic()
    receipt = call('/v1/merges', body, code=201)
    dt = (time.monotonic() - t0) * 1000
    wait_applied(receipt['seq'])
    # 水位原子性：合并水位-1 是合并前，合并水位是合并后，两侧都成立
    pre_j, pre_r = inspect('journal', receipt['seq'] - 1), inspect('rollup', receipt['seq'] - 1)
    post_j, post_r = inspect('journal', receipt['seq']), inspect('rollup', receipt['seq'])
    assert pre_j == pre_r and post_j == post_r
    assert pre_j != post_j
    results['snapshot_checks'] += 2
    # 副号冻结
    s_area, s_sec, s_rev = state_of(s)
    frozen = call('/v1/revisions',
                  rev_body(s, s_rev, s_area, s_sec, 1, token=f'{s}.frozen'), code=409)
    assert frozen['code'] == 'sample_frozen', frozen
    # 原请求重发仍取原回执（修订令牌与合并令牌各一次）
    replay_rev = call('/v1/revisions', rev_body(s, 1, s_area, s_sec, 30 + idx, token=f'{s}.1'))
    assert replay_rev == dict(up, replay=True)
    replay_merge = call('/v1/merges', body)
    assert replay_merge == dict(receipt, replay=True)
    results['resends'].append(dict(seq=receipt['seq']))
    results['merges'].append(dict(seq=receipt['seq'], primary=p, secondary=s,
                                  same_bucket=same_bucket, keep=keep,
                                  latency_ms=round(dt, 2)))
    return p, s, receipt, body


with ThreadPoolExecutor(max_workers=8) as pool:
    futures = [pool.submit(writer, w) for w in range(8)]
    try:
        time.sleep(0.4)

        # 1) 同桶合并 x4
        for i in range(4):
            do_merge(i, same_bucket=True)
        # 2) 跨桶/跨区合并 x7（两笔落另一区、两笔撤回式合并）
        for i in range(4, 11):
            do_merge(i, same_bucket=False,
                     cross_area=f'{PREFIX}-other' if i in (5, 8) else None,
                     withdraw=(i in (7, 9)))

        # 3) 竞争：另一操作员先改主号或副号，整次合并拒绝，水位不前进
        for i, changed in ((20, 'primary'), (21, 'secondary'), (22, 'primary')):
            p, s, r1, up = make_pair(i, same_bucket=(i % 2 == 0))
            if changed == 'primary':
                area, sec, rev = state_of(p)
                ahead = call('/v1/revisions',
                             rev_body(p, rev, area, sec, 77, token=f'{p}.race'), code=201)
                body = merge_body(p, s, rev, up['rev'], area, sec, 88)
            else:
                area, sec, rev = state_of(s)
                ahead = call('/v1/revisions',
                             rev_body(s, rev, area, sec, 77, token=f'{s}.race'), code=201)
                p_area, p_sec, p_rev = state_of(p)
                body = merge_body(p, s, p_rev, rev, p_area, p_sec, 88)
            wait_applied(ahead['seq'])
            rejected = call('/v1/merges', body, code=409)
            assert rejected['code'] == 'stale_revision', rejected
            # 整次合并被拒绝：没有任何 merges 行使用这个令牌，水位只被正常修订推进
            with stores.journal.connection() as db:
                assert body['token'] not in db.merge_by_token
            current = stores.journal.db.write_clock['water']
            wait_applied(current)
            both_sides(current)
            results['contention'].append(dict(changed=changed, code=rejected['code']))

        # 撤回式合并后主号仍可重新登记，副号保持冻结
        wp, ws, wrec, wbody = do_merge(30, same_bucket=True, withdraw=True)
        _, _, wp_rev = state_of(wp)
        re_register = call('/v1/revisions',
                           rev_body(wp, wp_rev, f'{PREFIX}-zoneA', START + 125, 41,
                                    token=f'{wp}.back'), code=201)
        wait_applied(re_register['seq'])
        both_sides(re_register['seq'])
        ws_area, ws_sec, ws_rev = state_of(ws)
        assert call('/v1/revisions',
                    rev_body(ws, ws_rev, ws_area, ws_sec, 1, token=f'{ws}.stillfrozen'),
                    code=409)['code'] == 'sample_frozen'
        results['reregister_after_withdraw'] = re_register['seq']

        # 4) 链式合并：主号合并后还能继续吸收新副号
        cp, cs, crec, cbody = do_merge(13, same_bucket=True)
        extra = f'{PREFIX}-extra-13'
        er = call('/v1/revisions', rev_body(extra, 0, f'{PREFIX}-zoneA', START + 301, 44), code=201)
        wait_applied(er['seq'])
        _, _, cp_rev = state_of(cp)
        chain_body = merge_body(cp, extra, cp_rev, 1, f'{PREFIX}-zoneA', START + 125, 66)
        chain = call('/v1/merges', chain_body, code=201)
        wait_applied(chain['seq'])
        both_sides(chain['seq'])
        # 已冻结副号不能再当副号
        fresh = f'{PREFIX}-fresh'
        call('/v1/revisions', rev_body(fresh, 0, f'{PREFIX}-zoneA', START + 127, 2), code=201)
        frozen2 = call('/v1/merges',
                       merge_body(fresh, cs, 1, 1, f'{PREFIX}-zoneA', START + 126, 1), code=409)
        assert frozen2['code'] == 'sample_frozen', frozen2

        # ---------- 读源正切 / 回切 ----------
        final_water = stores.journal.db.write_clock['water']
        wait_applied(final_water)

        def switch_to(target_lane):
            # 后台八路持续写入会让核验线很快落后，放宽允许差额（与 exercise.run 一致）
            panel_now = call('/v1/panel')
            call('/v1/reload', dict(edition=panel_now['route']['edition'],
                                    hold=False, max_lag=32,
                                    query_delay_ms=panel_now['route']['query_delay_ms']))
            current = call('/v1/panel')['route']
            proof = call('/v1/proofs', {'at': stores.rollup.db.applied_cursor['water']}, code=201)
            assert proof['passed'], proof
            return call('/v1/route', dict(lane=target_lane, epoch=current['epoch'],
                                          certificate=proof['id']))

        switched = switch_to('rollup')
        assert switched['lane'] == 'rollup'
        # 正切后重发已完成的合并：身份不变
        r1 = call('/v1/merges', cbody)
        assert r1 == dict(crec, replay=True)
        hist = call('/v1/merges', after=0, limit=200)['rows']
        assert any(h['seq'] == crec['seq'] and h['body']['primary'] == cp for h in hist)
        # 历史桶在旧水位仍等于合并前，两侧一致
        assert inspect('journal', crec['seq'] - 1) == inspect('rollup', crec['seq'] - 1)

        back = switch_to('journal')
        assert back['lane'] == 'journal'
        # 回切后再重发同一笔
        r2 = call('/v1/merges', cbody)
        assert r2 == dict(crec, replay=True)

        # 流重投：重投计数增加，桶不重复扣减/补记
        dup_before = stores.rollup.db.applied_cursor['duplicates']
        from fold.publisher import events
        with stores.journal.connection() as db:
            evs = events(db, crec['seq'] - 1, 5)
        merge_ev = next(e for e in evs if e['seq'] == crec['seq'])
        bus.xadd(shared.STREAM, {'event': json.dumps(merge_ev, separators=(',', ':'))})
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and stores.rollup.db.applied_cursor['duplicates'] <= dup_before:
            calculate(stores, bus)
            time.sleep(0.02)
        assert stores.rollup.db.applied_cursor['duplicates'] > dup_before
        snap_before = inspect('rollup', final_water)
        time.sleep(0.05)
        assert inspect('rollup', final_water) == snap_before, '重投导致桶重复扣减或补记'
        results['post_switch'] = dict(rollup_resend=r1['seq'], journal_resend=r2['seq'],
                                      duplicates=stores.rollup.db.applied_cursor['duplicates'])
    finally:
        writer_stop.set()

for f in futures:
    f.result()

# 泵停之前先让滚算追平到当前接收水位
head = stores.journal.db.write_clock['water']
wait_applied(head)
assert inspect('journal', head) == inspect('rollup', head)

stop.set()
for t in pump_threads:
    t.join(timeout=2)

lat = sorted(write_latencies)
p99 = lat[ceil(len(lat) * 0.99) - 1]
results.update(writers=8, first_writes=len(lat), write_p99_ms=round(p99, 2),
               write_max_ms=round(lat[-1], 2))
assert p99 <= 350, p99

results['final_buckets_each_side'] = len(inspect('rollup', head))
results['merge_count'] = len(results['merges'])
results['chain_merge'] = chain['seq']
assert results['merge_count'] >= 12

print(json.dumps(results, ensure_ascii=False, indent=1))
print('ALL MERGE DRILL CHECKS PASSED')
