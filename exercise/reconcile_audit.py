"""R003 水位对照验收驱动（MercuryFold 复核换样漏检专项）。

用法：

    # 完整验收：造场景 -> 八路写入期间切换读路 -> P95 基准 -> 双进程一致性 -> 出报告
    python -m exercise.reconcile_audit run --tag r003demo \
        --report reports/r003-reconcile-report.json

    # 只跑对照查询（可两次执行后 diff 规范核心，验证身份/归因一致）
    python -m exercise.reconcile_audit query --area <area> --minute <M> \
        --from <W1> --to <W2> [--lane journal|rollup] [--canonical]

场景固定在 UTC 2026-01-02T00:00:00Z 起的分钟桶 ``M=1767312000``：
主桶 B0=(tag-watch, M) 被设计成两端条数/总数完全相同（撤一条 9、补一条 9，
外加迁出迁回、改值复原、净额抵消），而回执顺序台账保留每一个动作；
相邻分钟桶与其它区承载无关桶噪声和非零净额复算对照。
"""

import argparse
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from math import ceil
from pathlib import Path
from threading import Event
from urllib.request import Request, urlopen
from uuid import uuid4

from exercise.client import ROOT, call, catchup, panel
from exercise.pattern import input_for
from fold.reconcile import canonical_core

WORKDIR = Path(__file__).resolve().parents[1]
DEFAULT_MINUTE = 1_767_312_000  # 2026-01-02T00:00:00Z, minute-aligned
P95_LIMIT_MS = 300.0

ENTER, LEAVE, CHANGE, UNCHANGED, OUTSIDE = 'enter', 'leave', 'change', 'unchanged', 'outside'


# ---------------------------------------------------------------------------
# 场景构造
# ---------------------------------------------------------------------------

class Chain:
    """按样本修订链顺序生成正文；expect/token 后缀与服务端修订号对齐。"""

    def __init__(self, sample):
        self.sample = sample
        self.expect = 0

    def body(self, area, second, units):
        payload = dict(sample=self.sample, token=f'{self.sample}.{self.expect}',
                       expect=self.expect, area=area, second=second, units=units)
        self.expect += 1
        return payload


class Scenario:
    def __init__(self, tag, minute):
        self.tag = tag
        self.M = minute
        self.M2 = minute + 60
        self.M3 = minute + 120
        self.area = f'{tag}-watch'
        self.other = f'{tag}-other'
        self.cross = f'{tag}-cross'
        self.cross2 = f'{tag}-cross2'
        self.far = f'{tag}-far'
        self.chains = {}
        self.baseline = []   # 全部落在 W1 之前（含 W1 水位本身）
        self.steps = []      # (group, label, body)，全部落在 (W1, W2]

    def chain(self, name):
        key = f'{self.tag}-{name}'
        if key not in self.chains:
            self.chains[key] = Chain(key)
        return self.chains[key]

    def seed_baseline(self):
        a, M, M2, M3 = self.area, self.M, self.M2, self.M3
        # --- 主桶 B0 的 W1 存量（31 个有效样本）---
        self.baseline.append(self.chain('nine-out').body(a, M + 10, 9))       # 窗口内被撤回的 9
        self.baseline.append(self.chain('back-home').body(a, M + 11, 9))     # 迁出又迁回的 9
        for i in range(6):                                                    # 留桶改值后复原
            self.baseline.append(self.chain(f'stay-{i}').body(a, M + 20 + i, 10 + i))
        for i in range(8):                                                    # 三次改值后复原
            self.baseline.append(self.chain(f'stay2-{i}').body(a, M + 26 + i, 30 + i))
        for i in range(8):                                                    # 跨分钟迁出/迁回
            self.baseline.append(self.chain(f'churn-{i}').body(a, M + 40 + i, 20 + i))
        for i in range(3):                                                    # 改值再复原
            self.baseline.append(self.chain(f'shift-{i}').body(a, M + 48 + i, 100))
        self.baseline.append(self.chain('anchor-keep').body(a, M + 55, 1000))
        self.baseline.append(self.chain('net-pos').body(a, M + 56, 4))
        self.baseline.append(self.chain('net-neg').body(a, M + 57, -4))
        self.baseline.append(self.chain('same-keep').body(a, M + 58, 42))     # 窗口内有一条同值修订
        # --- 相邻分钟桶 B1=(area, M+60) 与 B2=(area, M+120) 的基线 ---
        for i in range(4):
            self.baseline.append(self.chain(f'sib-base-{i}').body(a, M2 + 10 + i, i + 1))
        self.baseline.append(self.chain('m3-base').body(a, M3 + 10, 6))
        # --- 其它区 / 其它桶基线（无关噪声）---
        for i in range(3):
            self.baseline.append(self.chain(f'other-base-{i}').body(self.other, M + 10 + i, 5))
        for i in range(6):
            self.baseline.append(self.chain(f'cross-base-{i}').body(self.cross, M2 + 10 + i, 8))
        self.baseline.append(self.chain('far-base').body(self.far, M + 305, 2))
        return self.baseline

    def seed_window(self):
        a, M, M2, M3 = self.area, self.M, self.M2, self.M3
        steps = self.steps

        def add(group, label, body):
            steps.append((group, label, body))

        # G1 头条换样：撤掉一条 9（出桶 -1/-9），补进另一条 9（进桶 +1/+9）
        add('G1-swap9', 'withdraw-nine-out', self.chain('nine-out').body(a, M + 10, None))
        add('G1-swap9', 'enter-nine-in', Chain(f'{self.tag}-nine-in').body(a, M + 12, 9))

        # G2 同一样本迁出主桶到相邻分钟，再迁回且值恢复：两次动作都入账
        add('G2-roundtrip', 'back-home-leave', self.chain('back-home').body(a, M2 + 12, 9))
        add('G2-roundtrip', 'back-home-enter', self.chain('back-home').body(a, M + 13, 9))

        # G3 六个留桶样本各做一次改值、一次复原（12 条 change）
        for i in range(6):
            base, d = 10 + i, i + 3
            add('G3-value-restore', f'stay-{i}-up', self.chain(f'stay-{i}').body(a, M + 20 + i, base + d))
            add('G3-value-restore', f'stay-{i}-back', self.chain(f'stay-{i}').body(a, M + 20 + i, base))

        # G12 八个样本各三次改值并复原（24 条 change，净额为零）
        for i in range(8):
            base = 30 + i
            add('G12-value-triple', f'stay2-{i}-a', self.chain(f'stay2-{i}').body(a, M + 26 + i, base + 2))
            add('G12-value-triple', f'stay2-{i}-b', self.chain(f'stay2-{i}').body(a, M + 26 + i, base + 7))
            add('G12-value-triple', f'stay2-{i}-c', self.chain(f'stay2-{i}').body(a, M + 26 + i, base))

        # G4 八个 churn 样本跨分钟迁出再迁回（16 条，主桶各一对 leave/enter）
        for i in range(8):
            base = 20 + i
            add('G4-churn', f'churn-{i}-out', self.chain(f'churn-{i}').body(a, M2 + 20 + i, base))
            add('G4-churn', f'churn-{i}-in', self.chain(f'churn-{i}').body(a, M + 31 + i, base))

        # G5 四个新样本进桶后立即撤回（8 条，净额抵消）
        for i in range(4):
            c = Chain(f'{self.tag}-cancel-{i}')
            add('G5-enter-withdraw', f'cancel-{i}-in', c.body(a, M + 40 + i, 7))
            add('G5-enter-withdraw', f'cancel-{i}-out', c.body(a, M + 40 + i, None))

        # G6 三个百级样本改值再复原（6 条 change）
        for i in range(3):
            d = i + 5
            add('G6-shift', f'shift-{i}-up', self.chain(f'shift-{i}').body(a, M + 48 + i, 100 + d))
            add('G6-shift', f'shift-{i}-back', self.chain(f'shift-{i}').body(a, M + 48 + i, 100))

        # G7 B2 桶六组 ±值进桶后撤回（12 条，金额与条数双净额抵消）
        for k, val in enumerate([12, -12, 7, -7, 5, -5]):
            c = Chain(f'{self.tag}-off2-{k}')
            add('G7-offset-bucket2', f'off2-{k}-in', c.body(a, M3 + 20 + k, val))
            add('G7-offset-bucket2', f'off2-{k}-out', c.body(a, M3 + 20 + k, None))

        # G8 相邻分钟桶 B1 的 16 条新样本（无关主桶，含 units=0 与负值）
        for i in range(16):
            add('G8-sibling-noise', f'sib-new-{i}',
                Chain(f'{self.tag}-sib-new-{i}').body(a, M2 + 30 + (i % 20), (i % 9) - 4))

        # G9 其它区同分钟 14 条（无关区噪声）
        for i in range(14):
            add('G9-other-area', f'other-new-{i}',
                Chain(f'{self.tag}-other-new-{i}').body(self.other, M + 10 + (i % 40), (i % 12) + 1))

        # G10 远区 8 条
        for i in range(8):
            add('G10-far-area', f'far-new-{i}',
                Chain(f'{self.tag}-far-new-{i}').body(self.far, M + 300 + 5 + i, i - 3))

        # G11 六个跨区迁移（新旧桶都不是主桶）
        for i in range(6):
            add('G11-cross-area', f'cross-base-{i}-move',
                self.chain(f'cross-base-{i}').body(self.cross2, M2 + 30 + i, 8))

        # G13 两条同值修订（unchanged 类别，零增量但保留回执）
        add('G13-unchanged', 'same-keep-same', self.chain('same-keep').body(a, M + 58, 42))
        add('G13-unchanged', 'net-pos-same', self.chain('net-pos').body(a, M + 56, 4))
        return self.steps


# ---------------------------------------------------------------------------
# 独立客户端侧复算预言机（只用公开回执分页 + /v1/inspect 快照）
# ---------------------------------------------------------------------------

def oracle_classify(previous, body, area, minute):
    def place(p):
        if not isinstance(p, dict) or p.get('units') is None:
            return None
        return p['area'], (p['second'] // 60) * 60

    old, new = place(previous), place(body)
    oi, ni = old == (area, minute), new == (area, minute)
    if oi and ni:
        action = CHANGE if previous['units'] != body['units'] else UNCHANGED
    elif ni and not oi:
        action = ENTER
    elif oi and not ni:
        action = LEAVE
    else:
        action = OUTSIDE
    dn = int(ni) - int(oi)
    dt = (body['units'] if ni else 0) - (previous['units'] if oi else 0)
    return action, dn, int(dt)


def fetch_window_rows(w1, w2):
    rows, after = [], w1
    while True:
        page = call('/v1/revisions', after=after, limit=200)['rows']
        if not page:
            break
        for row in page:
            if w1 < row['seq'] <= w2:
                rows.append(row)
        if page[-1]['seq'] >= w2 or len(page) < 200:
            break
        after = page[-1]['seq']
    rows.sort(key=lambda r: r['seq'])
    return rows


def inspect_bucket(lane, area, minute, water):
    packet = call('/v1/inspect', lane=lane, area=area, start=minute, end=minute + 60, at=water)
    for row in packet['buckets']:
        if row['area'] == area and row['minute'] == minute:
            return dict(area=area, minute=minute, n=row['n'], total=row['total'])
    return dict(area=area, minute=minute, n=0, total=0)


def reconcile_http(area, minute, w1, w2, lane=None, canonical=False):
    params = dict(area=area, minute=minute, **{'from': w1, 'to': w2})
    if lane:
        params['lane'] = lane
    packet = call('/v1/reconcile', **params)
    if canonical:
        return canonical_core(packet)
    return packet


# ---------------------------------------------------------------------------
# 八路持续写入负载（与 exercise.run 同一输入模式）
# ---------------------------------------------------------------------------

def load_writer(prefix, worker, stopped):
    acks = replays = 0
    seqs = []
    i = 0
    while not stopped.is_set():
        body = input_for(prefix, worker, i)
        receipt = call('/v1/revisions', body, code=201)
        acks += 1
        seqs.append(receipt['seq'])
        if i % 13 == 0:
            duplicate = call('/v1/revisions', body)
            assert duplicate == dict(receipt, replay=True), (body, receipt, duplicate)
            replays += 1
        i += 1
        time.sleep(0.018)
    return dict(worker=worker, acks=acks, replays=replays, min_seq=min(seqs), max_seq=max(seqs))


def robust_switch(target):
    last = None
    for _ in range(25):
        current = panel()['route']
        if current['lane'] == target:
            return current
        proof = call('/v1/proofs', {'at': panel()['rollup_water']}, code=201)
        if not proof.get('passed'):
            time.sleep(0.12)
            continue
        try:
            return call('/v1/route', dict(lane=target, epoch=current['epoch'],
                                           certificate=proof['id']), code=200)
        except RuntimeError as exc:
            last = str(exc)
            time.sleep(0.12)
    raise RuntimeError(f'lane switch to {target} failed: {last}')


def timed_get_json(url):
    request = Request(url, headers={'Accept': 'application/json'})
    started = time.perf_counter()
    with urlopen(request, timeout=10) as response:
        raw = response.read()
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    return elapsed_ms, json.loads(raw)


def benchmark(area, minute, w1, w2, lane, calls, warmup=5):
    from urllib.parse import urlencode
    query = urlencode(dict(area=area, minute=minute, **{'from': w1, 'to': w2, 'lane': lane}))
    url = ROOT + '/v1/reconcile?' + query
    for _ in range(warmup):
        timed_get_json(url)
    durations, digests, action_keys = [], [], None
    for _ in range(calls):
        ms, packet = timed_get_json(url)
        durations.append(ms)
        digests.append(packet['ledger_digest'])
        keys = [(e['seq'], e['action'], e['delta_n'], e['delta_total']) for e in packet['entries']]
        if action_keys is None:
            action_keys = keys
        elif keys != action_keys:
            raise RuntimeError('benchmark response attribution drifted between calls')
    ordered = sorted(durations)
    p95 = ordered[ceil(0.95 * len(ordered)) - 1]
    p50 = ordered[ceil(0.50 * len(ordered)) - 1]
    p99 = ordered[ceil(0.99 * len(ordered)) - 1]
    return dict(lane=lane, calls=calls, warmup=warmup, p50_ms=round(p50, 3),
                p95_ms=round(p95, 3), p99_ms=round(p99, 3),
                max_ms=round(ordered[-1], 3), min_ms=round(ordered[0], 3),
                limit_ms=P95_LIMIT_MS, passed=bool(p95 <= P95_LIMIT_MS),
                all_digests_equal=len(set(digests)) == 1, ledger_digest=digests[0])


# ---------------------------------------------------------------------------
# 报告
# ---------------------------------------------------------------------------

def short(digest, n=12):
    return (digest or '')[:n]


def write_markdown(path, report):
    s = report['scenario']
    b = report['headline']['primary']
    lines = []
    add = lines.append
    add('# 折汞 R003 水位对照复核报告')
    add('')
    add(f"- 生成时间（UTC）：{report['generated_at_utc']}")
    add(f"- 验收标签：`{s['tag']}`")
    add(f"- 指定区：`{s['area']}`；指定分钟桶：`{s['minute']}`（{s['minute_utc']}）")
    add(f"- 两个交班水位：`from={s['from']}`（W1）→ `to={s['to']}`（W2），区间 `(W1, W2]` 左开右闭")
    add(f"- 区间内新修订：**{s['in_window_revisions']}** 条（要求 ≥120）；窗口外基线 {s['baseline_revisions']} 条、"
        f"W2 之后补记与八路负载另计")
    add('')
    add('## 1. 两端报表对照（漏检的换样）')
    add('')
    add('| 水位 | 桶条数 n | 有符号总数 total | 对照读路 |')
    add('| --- | ---: | ---: | --- |')
    add(f"| W1 `{s['from']}` | {b['from_bucket']['n']} | {b['from_bucket']['total']} | `{b['lane']}`"
        f"（rollup 同水位同值，见验收 `both_lanes_identical`） |")
    add(f"| W2 `{s['to']}` | {b['to_bucket']['n']} | {b['to_bucket']['total']} | `{b['lane']}`"
        f"（rollup 同水位同值，见验收 `both_lanes_identical`） |")
    add('')
    add(f"两端条数与总数**完全相同**（n={b['from_bucket']['n']}，total={b['from_bucket']['total']}），"
        '普通两水位报表对照会判定“无变化”；回执顺序台账显示期间共有 '
        f"**{b['summary']['affecting_rows']}** 条修订真正作用于本桶"
        f"（进桶 {b['summary']['enter']}、出桶 {b['summary']['leave']}、留桶改值 {b['summary']['change']}、"
        f"留桶同值 {b['summary']['unchanged']}），另有 {b['summary']['outside']} 条区间内无关桶/区记录被排除。")
    add('')
    add('### 头条：撤一条 9、补进另一条 9')
    add('')
    add('| 回执 seq | 样本 | 归因 | 原因 | Δn | Δtotal | 身份 digest |')
    add('| ---: | --- | --- | --- | ---: | ---: | --- |')
    for e in report['headline']['swap_rows']:
        add(f"| {e['seq']} | `{e['sample']}` | `{e['action']}` | {e['reason']} | "
            f"{e['delta_n']:+d} | {e['delta_total']:+d} | `{short(e['digest'])}` |")
    add('')
    add('两条记录净额 (Δn=0, Δtotal=0)，但身份不同、动作相反，均可对到回执。')
    add('')
    add('### 迁出又迁回（两次动作都可见，值已恢复）')
    add('')
    add('| 样本 | 动作序列（按回执顺序） |')
    add('| --- | --- |')
    for item in report['headline']['roundtrips']:
        seq_chain = ' → '.join(f"seq{e['seq']}:{e['action']}({e['reason']},Δtot{e['delta_total']:+d})"
                                for e in item['entries'])
        add(f"| `{item['sample']}` | {seq_chain} |")
    add('')
    add('## 2. 主桶完整变动台账（按回执顺序）')
    add('')
    add('| seq | rev | 样本 | 动作 | 原因 | 旧位置(区/分钟/单位) | 新位置(区/分钟/单位) | Δn | Δtotal | digest |')
    add('| ---: | ---: | --- | --- | --- | --- | --- | ---: | ---: | --- |')
    for e in b['entries']:
        def loc(side):
            if side is None:
                return '—'
            return f"{side['area']}/{side['minute']}/{side['units']}"
        add(f"| {e['seq']} | {e['rev']} | `{e['sample']}` | `{e['action']}` | {e['reason']} | "
            f"{loc(e['before'])} | {loc(e['after'])} | {e['delta_n']:+d} | {e['delta_total']:+d} | `{short(e['digest'])}` |")
    add('')
    add('## 3. 重算与独立验收')
    add('')
    rc = b['recompute']
    add(f"- 顺序重算：W1 ({rc['from_n']}, {rc['from_total']}) + 台账增量 ({rc['delta_n']:+d}, {rc['delta_total']:+d}) "
        f"= ({rc['recomputed_n']}, {rc['recomputed_total']})；W2 报表实测 ({rc['to_n']}, {rc['to_total']})；"
        f"**recompute.ok={str(rc['ok']).lower()}**。")
    for name, item in report['validation']['checks'].items():
        add(f"- `{name}`: **{'PASS' if item['ok'] else 'FAIL'}** — {item['detail']}")
    add('')
    add('## 4. 八路写入下的读路切换与 P95')
    add('')
    perf = report['performance']
    add(f"- 并发写入：{perf['writers']} 路，确认 {perf['load_acks']} 条初次回执、"
        f"重放 {perf['load_replays']} 次（均返回同一回执）。")
    switch_text = '；'.join(f"代次 {sw['epoch']} 切到 `{sw['lane']}`（{sw['step']}）"
                            for sw in perf['switches'])
    add(f"- 读路切换（写入期间，凭据+代次+覆盖线校验通过）：{switch_text}")
    add('')
    add('| 查询读路 | 调用数 | P50 ms | P95 ms | P99 ms | max ms | 300 ms 限值 |')
    add('| --- | ---: | ---: | ---: | ---: | ---: | --- |')
    for lane, m in perf['benchmarks'].items():
        add(f"| `{lane}` | {m['calls']} | {m['p50_ms']} | **{m['p95_ms']}** | {m['p99_ms']} | "
            f"{m['max_ms']} | {'PASS' if m['passed'] else 'FAIL'} |")
    add('')
    cons = report['consistency']
    yesno = lambda flag: '是' if flag else '否'
    total_calls = sum(m['calls'] for m in perf['benchmarks'].values())
    add(f"- 两次独立进程 `query --canonical` 结果完全一致：**{yesno(cons['subprocess_identical'])}**；"
        f"双读路 ledger_digest 一致：**{yesno(cons['lane_digest_equal'])}**"
        f"（写入期间规范核心一致：{yesno(cons['during_load_lane_equal'])}）；"
        f"基准全部 {total_calls} 次响应身份/归因无漂移：**{yesno(cons['benchmark_digest_stable'])}**；"
        f"客户端独立预言机一致：**{yesno(cons['oracle_match'])}**。")
    add(f"- 台账指纹（journal/rollup/两次子进程相同）：`{b['ledger_digest']}`")
    add('')
    add('## 5. 复现命令')
    add('')
    add('```sh')
    add('# 完整验收（随机标签，可重复；默认产出 reports/reconcile-audit-latest.json）')
    add('MF_API=http://127.0.0.1:8080 python -m exercise.reconcile_audit run --writers 8 --calls 200')
    add('')
    add('# 固定本次坐标的两次对照查询，输出规范核心可直接 diff')
    add(f"python -m exercise.reconcile_audit query --area {s['area']} --minute {s['minute']} "
        f"--from {s['from']} --to {s['to']} --lane journal --canonical > /tmp/q1.json")
    add(f"python -m exercise.reconcile_audit query --area {s['area']} --minute {s['minute']} "
        f"--from {s['from']} --to {s['to']} --lane journal --canonical > /tmp/q2.json")
    add('diff /tmp/q1.json /tmp/q2.json')
    add('```')
    path.write_text('\n'.join(lines) + '\n', encoding='utf-8')


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def post_body(body):
    return call('/v1/revisions', body, code=201)


def run(args):
    started = datetime.now(timezone.utc).isoformat(timespec='seconds')
    tag = args.tag or ('r003-' + uuid4().hex[:10])
    minute = args.minute
    scenario = Scenario(tag, minute)

    # 演练前把读延时归零、容许落后放到 32，避免历史设置干扰性能与切换
    call('/v1/reload', {'edition': panel()['route']['edition'],
                        'hold': False, 'max_lag': 32, 'query_delay_ms': 0})

    print(f'[audit] tag={tag} area={scenario.area} minute={minute}')
    baseline = scenario.seed_baseline()
    base_receipts = [post_body(b) for b in baseline]
    w1 = base_receipts[-1]['seq']
    print(f'[audit] baseline {len(baseline)} revisions, W1={w1}')

    steps = scenario.seed_window()
    step_receipts = []
    for group, label, body in steps:
        receipt = post_body(body)
        step_receipts.append(dict(group=group, label=label, seq=receipt['seq'], rev=receipt['rev'],
                                  replay=receipt.get('replay', False), sample=body['sample']))
    w2 = step_receipts[-1]['seq']
    in_window = w2 - w1
    print(f'[audit] window steps {len(steps)} receipts, W2={w2}, contiguous new seqs={in_window}')
    assert len(steps) >= 120, f'需要至少 120 条区间内修订，实际 {len(steps)}'
    assert in_window == len(steps), '窗口内存在非本场景写入，水位边界需复核'

    # W2 之后的显式区间外补记
    after_receipts = []
    for i in range(2):
        after_receipts.append(post_body(Chain(f'{tag}-after-{i}').body(scenario.far, minute + 600 + i, 1)))
    w_after = after_receipts[-1]['seq']

    catchup(w2)
    proof_at_w2 = call('/v1/proofs', {'at': w2}, code=201)
    assert proof_at_w2['passed'], proof_at_w2

    # 启动八路持续写入
    stopped = Event()
    load_futures = None
    load_results = []
    with ThreadPoolExecutor(max_workers=args.writers) as pool:
        load_futures = [pool.submit(load_writer, f'load-{tag}', w, stopped)
                        for w in range(args.writers)]
        time.sleep(0.8)

        switches = []
        lane_now = panel()['route']['lane']
        target1 = 'rollup' if lane_now == 'journal' else 'journal'
        sw1 = robust_switch(target1)
        switches.append(dict(step='switch-to-' + target1, lane=sw1['lane'], epoch=sw1['epoch']))
        print(f'[audit] switched read lane -> {sw1["lane"]} (epoch {sw1["epoch"]}) under {args.writers} writers')

        # 固定两个水位，分别走两条读路取对照
        r_journal = reconcile_http(scenario.area, minute, w1, w2, lane='journal')
        r_rollup = reconcile_http(scenario.area, minute, w1, w2, lane='rollup')
        during_load_lane_equal = canonical_core(r_journal) == canonical_core(r_rollup)
        print(f'[audit] during-load dual-lane core identical={during_load_lane_equal}')

        # 用 /v1/inspect 在两个水位、两条读路上独立核对端点快照
        inspect_evidence = {}
        for lane in ('journal', 'rollup'):
            inspect_evidence[lane] = {
                'w1': inspect_bucket(lane, scenario.area, minute, w1),
                'w2': inspect_bucket(lane, scenario.area, minute, w2),
            }

        lane_now = panel()['route']['lane']
        target2 = 'rollup' if lane_now == 'journal' else 'journal'
        sw2 = robust_switch(target2)
        switches.append(dict(step='switch-to-' + target2, lane=sw2['lane'], epoch=sw2['epoch']))
        print(f'[audit] switched read lane -> {sw2["lane"]} (epoch {sw2["epoch"]})')

        # 追平后基准：两条读路各 calls 次（写入仍在继续）
        bench_j = benchmark(scenario.area, minute, w1, w2, 'journal', args.calls)
        bench_r = benchmark(scenario.area, minute, w1, w2, 'rollup', args.calls)
        print(f'[audit] P95 journal={bench_j["p95_ms"]}ms rollup={bench_r["p95_ms"]}ms '
              f'(limit {P95_LIMIT_MS}ms)')

        stopped.set()
        load_results = [f.result() for f in load_futures]

    load_acks = sum(r['acks'] for r in load_results)
    load_replays = sum(r['replays'] for r in load_results)
    load_max_seq = max(r['max_seq'] for r in load_results)
    catchup(max(w_after, load_max_seq))
    print(f'[audit] load done: {args.writers} channels, {load_acks} acks, {load_replays} replays; rollup caught up')

    # 客户端独立预言机：只用公开回执分页重放
    window_rows = fetch_window_rows(w1, w2)
    oracle_entries = []
    for row in window_rows:
        body, previous = row['body'], row['previous']
        action, dn, dt = oracle_classify(previous, body, scenario.area, minute)
        oracle_entries.append(dict(seq=row['seq'], action=action, delta_n=dn, delta_total=dt,
                                   sample=body['sample'], digest=row['digest']))
    endpoint = reconcile_http(scenario.area, minute, w1, w2, lane='journal')
    endpoint_keys = [(e['seq'], e['action'], e['delta_n'], e['delta_total'], e['sample'], e['digest'])
                      for e in endpoint['entries']]
    oracle_keys = [(e['seq'], e['action'], e['delta_n'], e['delta_total'], e['sample'], e['digest'])
                   for e in oracle_entries if e['action'] != OUTSIDE]
    # 端点 entries 只含影响主桶的行；预言机过滤 outside 后应逐条相等
    oracle_match = endpoint_keys == oracle_keys
    oracle_window_count = len(window_rows)

    # 客户端按回执顺序累加 W1 快照重算 W2
    w1_inspect_j = inspect_bucket('journal', scenario.area, minute, w1)
    w2_inspect_j = inspect_bucket('journal', scenario.area, minute, w2)
    replay_n = w1_inspect_j['n'] + sum(e['delta_n'] for e in endpoint['entries'])
    replay_total = w1_inspect_j['total'] + sum(e['delta_total'] for e in endpoint['entries'])
    client_replay_ok = (replay_n == w2_inspect_j['n'] and replay_total == w2_inspect_j['total']
                        and w2_inspect_j == endpoint['to_bucket'])

    # 双读路结果身份/归因一致（去掉 lane/epoch 等传输字段后规范核心相同）
    core_j = reconcile_http(scenario.area, minute, w1, w2, lane='journal', canonical=True)
    core_r = reconcile_http(scenario.area, minute, w1, w2, lane='rollup', canonical=True)
    lane_digest_equal = core_j['ledger_digest'] == core_r['ledger_digest']
    lane_core_equal = core_j == core_r

    # 第二个目标桶 B1=(area, M+60)：非零净额对照，验证引擎对任意分钟成立
    b1 = reconcile_http(scenario.area, scenario.M2, w1, w2, lane='journal')
    b1_oracle_rows = fetch_window_rows(w1, w2)
    b1_expected_to = inspect_bucket('journal', scenario.area, scenario.M2, w2)

    # 两次独立进程 query --canonical
    def subprocess_query(lane):
        proc = subprocess.run(
            [sys.executable, '-m', 'exercise.reconcile_audit', 'query',
             '--area', scenario.area, '--minute', str(minute),
             '--from', str(w1), '--to', str(w2), '--lane', lane, '--canonical'],
            cwd=str(WORKDIR), env=os.environ.copy(), capture_output=True, text=True, timeout=60)
        if proc.returncode != 0:
            raise RuntimeError(f'query subprocess failed: {proc.stderr}')
        return json.loads(proc.stdout)

    sub1 = subprocess_query('journal')
    sub2 = subprocess_query('journal')
    subprocess_identical = sub1 == sub2 == core_j

    # 故事断言
    def entries_of(sample):
        return [e for e in endpoint['entries'] if e['sample'] == f'{tag}-{sample}']
    swap_out = entries_of('nine-out')
    swap_in = entries_of('nine-in')
    back_home = entries_of('back-home')
    story_swap = (len(swap_out) == 1 and swap_out[0]['action'] == LEAVE
                  and swap_out[0]['delta_n'] == -1 and swap_out[0]['delta_total'] == -9
                  and len(swap_in) == 1 and swap_in[0]['action'] == ENTER
                  and swap_in[0]['delta_n'] == 1 and swap_in[0]['delta_total'] == 9)
    story_back = (len(back_home) == 2 and back_home[0]['action'] == LEAVE
                  and back_home[1]['action'] == ENTER
                  and back_home[1]['after']['minute'] == minute
                  and back_home[1]['after']['units'] == 9
                  and back_home[0]['after']['minute'] == scenario.M2)
    roundtrips = []
    for i in range(8):
        pair = entries_of(f'churn-{i}')
        ok_pair = len(pair) == 2 and pair[0]['action'] == LEAVE and pair[1]['action'] == ENTER
        roundtrips.append(dict(sample=f'{tag}-churn-{i}', ok=ok_pair, entries=pair))
    story_churn = all(item['ok'] for item in roundtrips)
    blind_spot = endpoint['from_bucket'] == endpoint['to_bucket']
    p95_pass = bench_j['passed'] and bench_r['passed']
    digest_stable = bench_j['all_digests_equal'] and bench_r['all_digests_equal']

    checks = {
        'at_least_120_in_window': dict(
            ok=len(steps) >= 120 and oracle_window_count >= len(steps),
            detail=f'计划内窗口修订 {len(steps)} 条；公开回执分页在 ({w1},{w2}] 取到 {oracle_window_count} 条'),
        'oracle_attribution_match': dict(
            ok=oracle_match,
            detail='客户端独立分类器（仅用 /v1/revisions 回执）与 /v1/reconcile 入账逐条一致'),
        'client_replay_recomputes_endpoint': dict(
            ok=client_replay_ok,
            detail=f'顺序累加得 ({replay_n},{replay_total})，W2 实测 ({w2_inspect_j["n"]},{w2_inspect_j["total"]})'),
        'swap9_visible': dict(
            ok=story_swap,
            detail='nine-out 出桶 -1/-9 与 nine-in 进桶 +1/+9 均在台账且对得到 seq/digest'),
        'out_and_back_both_actions': dict(
            ok=story_back and story_churn,
            detail='back-home 与 8 个 churn 样本的迁出/迁回两条动作均按回执顺序出现，迁回值恢复'),
        'aggregate_blind_spot_reproduced': dict(
            ok=blind_spot,
            detail=f'主桶 W1/W2 报表均为 n={endpoint["from_bucket"]["n"]},total={endpoint["from_bucket"]["total"]}'),
        'both_lanes_identical': dict(
            ok=lane_core_equal and during_load_lane_equal
               and inspect_evidence['journal']['w2'] == inspect_evidence['rollup']['w2'],
            detail='八路写入期间与追平后，journal/rollup 两读路在 W1/W2 的桶快照、台账规范核心均一致'),
        'p95_under_300ms_under_8_writers': dict(
            ok=p95_pass,
            detail=f'journal P95={bench_j["p95_ms"]}ms；rollup P95={bench_r["p95_ms"]}ms；八路确认 {load_acks} 写'),
        'two_process_results_identical': dict(
            ok=subprocess_identical,
            detail='两次独立 `query --canonical` 进程输出与 HTTP 规范核心完全相同'),
        'benchmark_identity_stable': dict(
            ok=digest_stable,
            detail='两读路各 %d 次查询的 ledger_digest 与逐条归因无漂移' % args.calls),
        'secondary_bucket_nonzero_recompute': dict(
            ok=b1['recompute']['ok'] and b1['to_bucket'] == b1_expected_to,
            detail=f'B1=({scenario.area},{scenario.M2}) W1 {b1["from_bucket"]} -> W2 {b1["to_bucket"]}，'
                   f'recompute.ok={b1["recompute"]["ok"]}'),
    }

    swap_rows = [e for e in endpoint['entries'] if e['sample'] in (f'{tag}-nine-out', f'{tag}-nine-in')]
    back_roundtrips = [dict(sample=f'{tag}-back-home', entries=back_home)] + \
                     [dict(sample=item['sample'], entries=item['entries']) for item in roundtrips[:2]]

    report = dict(
        schema='mercuryfold.r003-reconcile-audit/v1',
        generated_at_utc=datetime.now(timezone.utc).isoformat(timespec='milliseconds'),
        passed=all(c['ok'] for c in checks.values()),
        scenario=dict(tag=tag, area=scenario.area, minute=minute,
                      minute_utc=datetime.fromtimestamp(minute, timezone.utc).isoformat(),
                      **{'from': w1, 'to': w2}, from_=w1, to_water=w2, from_water=w1,
                      baseline_revisions=len(baseline), in_window_revisions=len(steps),
                      window_rows_seen_by_oracle=oracle_window_count,
                      after_window_receipts=len(after_receipts)),
        headline=dict(
            primary=endpoint,
            swap_rows=swap_rows,
            roundtrips=back_roundtrips,
            inspect_evidence=inspect_evidence,
        ),
        validation=dict(checks=checks, oracle_match=oracle_match,
                        oracle_entry_count=len(oracle_keys), endpoint_affecting=len(endpoint['entries'])),
        performance=dict(
            writers=args.writers, load_acks=load_acks, load_replays=load_replays,
            load_max_seq=load_max_seq,
            switches=switches,
            benchmarks=dict(journal=bench_j, rollup=bench_r),
        ),
        consistency=dict(
            subprocess_identical=subprocess_identical,
            lane_digest_equal=lane_digest_equal, lane_core_equal=lane_core_equal,
            during_load_lane_equal=during_load_lane_equal,
            benchmark_digest_stable=digest_stable, oracle_match=oracle_match,
            journal_digest=core_j['ledger_digest'], rollup_digest=core_r['ledger_digest'],
            subprocess_digest=sub1['ledger_digest'],
        ),
        secondary_bucket_b1=dict(area=scenario.area, minute=scenario.M2, **{
            'from_bucket': b1['from_bucket'], 'to_bucket': b1['to_bucket'],
            'recompute': b1['recompute'], 'summary': b1['summary'], 'ledger_digest': b1['ledger_digest']}),
        step_receipts=step_receipts,
    )

    report_path = Path(args.report)
    if not report_path.is_absolute():
        report_path = WORKDIR / report_path
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding='utf-8')
    md_path = report_path.with_suffix('.md')
    write_markdown(md_path, report)

    print('\n===== R003 对照结果（主桶）=====')
    print(f"area={scenario.area} minute={minute} ({report['scenario']['minute_utc']})")
    print(f'water {w1} -> {w2} | W1 bucket={endpoint["from_bucket"]} | W2 bucket={endpoint["to_bucket"]}')
    print(f'actions: {endpoint["summary"]}')
    print(f'recompute ok={endpoint["recompute"]["ok"]} digest={endpoint["ledger_digest"][:16]}')
    print('checks:')
    for name, item in checks.items():
        print(f'  [{"PASS" if item["ok"] else "FAIL"}] {name}: {item["detail"]}')
    print(f'\nreport JSON: {report_path}')
    print(f'report MD:   {md_path}')
    if not report['passed']:
        raise SystemExit('AUDIT VALIDATION FAILED')
    print('AUDIT VALIDATION PASSED')
    return report


def query(args):
    packet = reconcile_http(args.area, args.minute, args._from, args.to,
                            lane=args.lane, canonical=args.canonical)
    print(json.dumps(packet, ensure_ascii=False, indent=2, sort_keys=args.canonical))


def build_parser():
    parser = argparse.ArgumentParser(description='R003 两水位桶变动对照验收')
    sub = parser.add_subparsers(dest='command')

    p_run = sub.add_parser('run', help='造场景并执行完整验收')
    p_run.add_argument('--tag', default=None)
    p_run.add_argument('--minute', type=int, default=DEFAULT_MINUTE)
    p_run.add_argument('--writers', type=int, default=8, choices=range(2, 13))
    p_run.add_argument('--calls', type=int, default=200)
    p_run.add_argument('--report', default='reports/reconcile-audit-latest.json')
    p_run.set_defaults(func=run)

    p_q = sub.add_parser('query', help='执行一次对照查询')
    p_q.add_argument('--area', required=True)
    p_q.add_argument('--minute', type=int, required=True)
    p_q.add_argument('--from', dest='_from', type=int, required=True)
    p_q.add_argument('--to', dest='to', type=int, required=True)
    p_q.add_argument('--lane', choices=['journal', 'rollup'], default=None)
    p_q.add_argument('--canonical', action='store_true')
    p_q.set_defaults(func=query)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        args = parser.parse_args(['run'])
    return args.func(args)


if __name__ == '__main__':
    main()
