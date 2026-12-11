"""可控验收输入：构造与现场 bundle 同构的确定性场景，用于离线验证失败路径。

三种（加一个空跑）输入：
- good            基线通过：8 通道、三窗口均有重叠首写、4 个中途水位全部自洽；
- tampered_read   在 good 基础上把 mid-2（固定水位 S60 的迁桶读）桶证据改错；
- serial_replay   单通道、全程串行、无跨通道重叠；
- empty_run       没有任何回执/写入/读证据。

`--selftest` 直接在内存里跑 evaluate 并断言退出码；`--emit-fixtures` 落盘成 JSON，
可用 `python -m exercise.acceptance --input <file>` 复判。
"""

import copy
import json
from pathlib import Path

from exercise.acceptance import (
    EXIT_NO_CONCURRENCY,
    EXIT_PASS,
    EXIT_READ_MISMATCH,
    SCHEMA,
    WINDOW_FORWARD,
    WINDOW_RELOAD,
    WINDOW_ROLLBACK,
)
from exercise.acceptance.core import evaluate_bundle, recompute_buckets
from exercise.acceptance.pattern import (
    ANCHOR_START,
    WINDOW_END,
    cycle_events,
    window_params,
)

FIXTURE_AREA = 'fixaccept-mig'
FIXTURE_WINDOW = dict(start=ANCHOR_START, end=WINDOW_END, area=FIXTURE_AREA)


def _iso(seconds):
    # 夹具时间是相对秒；给一个固定的可读墙钟，避免依赖当前时间。
    base = '2026-01-01T00:00:'
    whole = int(seconds)
    frac = int(round((seconds - whole) * 1000))
    return f'{base}{whole:02d}.{frac:03d}Z'


def _row_from_event(seq, worker, cycle, role, body, first, t_start, duration=0.05):
    t_end = round(t_start + duration, 3)
    return dict(
        worker=worker, cycle=cycle, role=role,
        kind='first' if first else 'revision',
        sample=body['sample'], token=body['token'], seq=seq,
        rev=body['expect'] + 1, replay=False, code=201,
        t_start=round(t_start, 3), t_end=t_end,
        wall_start=_iso(t_start), wall_end=_iso(t_end),
        units=body['units'], second=body['second'], area=body['area'])


def _receipt(seq, body):
    return dict(seq=seq, rev=body['expect'] + 1, body=copy.deepcopy(body))


def _read(rid, order, kind, water, t_start, t_end, declared_extra,
          params=None, window=None, expected_generation=None, receipts=None):
    params = dict(params or FIXTURE_WINDOW)
    expected = recompute_buckets(
        receipts, water, params.get('start', ANCHOR_START),
        params.get('end', WINDOW_END), params.get('area'))
    declared = dict(declared_extra)
    declared.setdefault('water', water)
    return dict(id=rid, order=order, kind=kind, window=window,
                 path='/v1/buckets' if kind != 'final_tail' else '/v1/inspect',
                 params=params, t_start=round(t_start, 3), t_end=round(t_end, 3),
                 wall_start=_iso(t_start), wall_end=_iso(t_end), status=200,
                 attempts=1, declared=declared, buckets=expected,
                 **({'expected_generation': expected_generation} if expected_generation else {}))


def build_good(run_id='fixture-good'):
    prefix = 'fixaccept'
    writers = 8
    wave_starts = [0.80, 2.20, 3.35, 5.25]   # 四个波次，后三个的首写落在三个窗口内
    windows = {
        WINDOW_FORWARD: dict(label='正切（读路正向切换）', start=2.05, end=2.62,
                             attempts=1, operation='proof+route journal->rollup'),
        WINDOW_RELOAD: dict(label='热重载（设定版本更新）', start=3.20, end=3.60,
                            attempts=1, operation='reload delay 420->0 edition 2->3'),
        WINDOW_ROLLBACK: dict(label='回切（换回启动读源）', start=5.05, end=5.62,
                              attempts=1, operation='proof+route rollup->journal'),
    }

    write_rows = []
    receipts = []
    seq = 0
    # 提交顺序：波次 -> 角色 -> 通道；锚点 w0/c0 的四个回执 seq 恰为 1/9/17/25。
    for wave, wave_t0 in enumerate(wave_starts):
        events_by_worker = {w: cycle_events(prefix, w, wave) for w in range(writers)}
        for role_index in range(4):
            role, body0, first0 = events_by_worker[0][role_index]
            for worker in range(writers):
                role, body, first = events_by_worker[worker][role_index]
                seq += 1
                t_start = wave_t0 + worker * 0.018 + role_index * 0.09
                write_rows.append(_row_from_event(
                    seq, worker, wave, role, body, first, t_start))
                receipts.append(_receipt(seq, body))

    s59, s60, sneg, swd = 1, 9, 17, 25
    max_seq = seq  # 128

    # 回切后再补一组未走完生命周期的迁移写入，使收尾桶非空（8 条 +7 迁桶结果）。
    open_rows = []
    open_receipts = []
    for worker in range(writers):
        for role_index, (role, body, first) in enumerate(cycle_events(prefix, worker, 99)[:2]):
            seq += 1
            t_start = 6.00 + worker * 0.02 + role_index * 0.10
            row = _row_from_event(seq, worker, 99, role, body, first, t_start)
            open_rows.append(row)
            open_receipts.append(_receipt(seq, body))
    write_rows.extend(open_rows)
    receipts.extend(open_receipts)
    tail_water = seq  # 144

    gen_pre = dict(lane='journal', epoch=1, edition=2, query_delay_ms=420)
    gen_fwd = dict(lane='rollup', epoch=2, edition=2, query_delay_ms=420)
    gen_reload = dict(lane='rollup', epoch=2, edition=3, query_delay_ms=0)
    gen_back = dict(lane='journal', epoch=3, edition=3, query_delay_ms=0)

    reads = [
        _read('old-cross', 0, 'old_cross', 9, 1.90, 2.78, gen_pre,
              window=WINDOW_FORWARD, receipts=receipts, expected_generation=gen_pre),
        _read('mid-1', 1, 'pinned_mid', s59, 2.30, 2.72,
              dict(lane='journal', epoch=2, edition=2, query_delay_ms=420),
              params={**FIXTURE_WINDOW, 'lane': 'journal'},
              window=WINDOW_FORWARD, receipts=receipts),
        _read('mid-2', 2, 'pinned_mid', s60, 2.35, 2.77,
              dict(lane='journal', epoch=2, edition=2, query_delay_ms=420),
              params={**FIXTURE_WINDOW, 'lane': 'journal'},
              window=WINDOW_FORWARD, receipts=receipts),
        _read('mid-3', 3, 'pinned_mid', sneg, 3.25, 3.31,
              dict(lane='journal', epoch=2, edition=3, query_delay_ms=0),
              params={**FIXTURE_WINDOW, 'lane': 'journal'},
              window=WINDOW_RELOAD, receipts=receipts),
        _read('mid-4', 4, 'pinned_mid', swd, 3.26, 3.32,
              dict(lane='journal', epoch=2, edition=3, query_delay_ms=0),
              params={**FIXTURE_WINDOW, 'lane': 'journal'},
              window=WINDOW_RELOAD, receipts=receipts),
        _read('w1-new', 5, 'window_new', s60, 2.63, 2.70, gen_fwd,
              window=WINDOW_FORWARD, receipts=receipts, expected_generation=gen_fwd),
        _read('w2-new', 6, 'window_new', swd, 3.61, 3.66, gen_reload,
              window=WINDOW_RELOAD, receipts=receipts, expected_generation=gen_reload),
        _read('w3-new', 7, 'window_new', 128, 5.63, 5.69, gen_back,
              window=WINDOW_ROLLBACK, receipts=receipts, expected_generation=gen_back),
        _read('tail-journal', 8, 'final_tail', tail_water, 6.50, 6.55,
              dict(gen_back, lane='journal'),
              params={**FIXTURE_WINDOW, 'lane': 'journal'}, receipts=receipts),
        _read('tail-rollup', 9, 'final_tail', tail_water, 6.56, 6.61,
              dict(gen_back, lane='rollup'),
              params={**FIXTURE_WINDOW, 'lane': 'rollup'}, receipts=receipts),
    ]

    return dict(
        schema=SCHEMA, mode='fixture', run_id=run_id, api_base='fixture://controlled',
        writers=writers, started_at='2026-01-01T00:00:00.000Z',
        duration_seconds=6.7, budget_seconds=45, clock='seconds_since_run_start',
        prefix=prefix, area=FIXTURE_AREA, window=FIXTURE_WINDOW,
        windows=windows,
        generations=dict(initial=dict(lane='journal', epoch=1, edition=1, query_delay_ms=0),
                         pre_forward=gen_pre, post_forward=gen_fwd,
                         post_reload=gen_reload, post_rollback=gen_back),
        anchor=dict(worker=0, cycle=0, m59=s59, m60=s60, mneg=sneg, mwd=swd),
        receipts=receipts, write_rows=write_rows, reads=reads,
        chain_check=dict(observed=len({r['seq'] for r in write_rows}),
                         history=len(receipts), missing=[]),
    )


def build_tampered_read():
    bundle = build_good('fixture-tampered-read')
    target = next(r for r in bundle['reads'] if r['id'] == 'mid-2')
    # 把固定水位 S60 的迁桶读证据“改错”：新分钟桶 total 7 -> 70，并多造一个桶。
    tampered = copy.deepcopy(target['buckets'])
    for row in tampered:
        if int(row['minute']) == ANCHOR_START + 60 and row['area'] == FIXTURE_AREA:
            row['total'] = 70
    tampered.append(dict(area=FIXTURE_AREA, minute=ANCHOR_START + 120, n=1, total=999))
    target['buckets'] = tampered
    target['tamper_note'] = 'controlled_tamper: mid-2 buckets altered'
    return bundle


def build_serial_replay():
    prefix = 'fixserial'
    windows = {
        WINDOW_FORWARD: dict(label='正切（读路正向切换）', start=2.00, end=2.50, attempts=1),
        WINDOW_RELOAD: dict(label='热重载（设定版本更新）', start=3.00, end=3.40, attempts=1),
        WINDOW_ROLLBACK: dict(label='回切（换回启动读源）', start=4.00, end=4.40, attempts=1),
    }
    write_rows = []
    receipts = []
    seq = 0
    t = 2.05

    def add(body, role, first, window_first=False):
        nonlocal seq, t
        seq += 1
        row = _row_from_event(seq, 'serial', 0, role, body, first, t, duration=0.04)
        write_rows.append(row)
        receipts.append(_receipt(seq, body))
        t = round(t + 0.04 + 0.01, 3)  # 严格串行：下一笔开始于上一笔结束之后

    # 锚点样本完整生命周期（含 59->60、负值、撤回），首写落在 forward 窗口。
    for role, body, first in cycle_events(prefix, 0, 0):
        add(body, role, first)
    # 另外两个窗口各放一条串行首写。
    for tag, at_second, units in (('reload', ANCHOR_START + 59, -2),
                                  ('rollback', ANCHOR_START + 60, 5)):
        body = dict(sample=f'{prefix}-{tag}', token=f'{prefix}-{tag}.r0', expect=0,
                    area=FIXTURE_AREA, second=at_second, units=units)
        # 把时间挪到对应窗口内（_row_from_event 使用当前 t，这里直接重写时间）。
        before = len(write_rows)
        add(body, 'm59', True)
        row = write_rows[-1]
        window_start = {'reload': 3.05, 'rollback': 4.05}[tag]
        row['t_start'] = window_start
        row['t_end'] = round(window_start + 0.04, 3)
        row['wall_start'] = _iso(window_start)
        row['wall_end'] = _iso(row['t_end'])
        receipts[-1] = _receipt(row['seq'], body)

    reads = [
        _read('serial-mid-1', 1, 'pinned_mid', 1, 2.60, 2.66,
              dict(lane='journal', epoch=1, edition=1, query_delay_ms=0),
              params={**FIXTURE_WINDOW, 'lane': 'journal'}, receipts=receipts),
        _read('serial-mid-2', 2, 'pinned_mid', 2, 2.70, 2.76,
              dict(lane='journal', epoch=1, edition=1, query_delay_ms=0),
              params={**FIXTURE_WINDOW, 'lane': 'journal'}, receipts=receipts),
        _read('serial-mid-3', 3, 'pinned_mid', 4, 2.80, 2.86,
              dict(lane='journal', epoch=1, edition=1, query_delay_ms=0),
              params={**FIXTURE_WINDOW, 'lane': 'journal'}, receipts=receipts),
    ]
    return dict(schema=SCHEMA, mode='fixture', run_id='fixture-serial-replay',
                api_base='fixture://controlled', writers=8,
                started_at='2026-01-01T00:00:00.000Z', duration_seconds=3.0,
                budget_seconds=45, clock='seconds_since_run_start',
                prefix=prefix, area=FIXTURE_AREA, window=FIXTURE_WINDOW,
                windows=windows, generations={}, anchor=dict(),
                receipts=receipts, write_rows=write_rows, reads=reads,
                chain_check=dict(observed=len(write_rows), history=len(receipts), missing=[]))


def build_empty_run():
    return dict(schema=SCHEMA, mode='fixture', run_id='fixture-empty',
                api_base='fixture://controlled', writers=8,
                started_at='2026-01-01T00:00:00.000Z', duration_seconds=0.2,
                budget_seconds=45, clock='seconds_since_run_start',
                prefix='fixempty', area=FIXTURE_AREA, window=FIXTURE_WINDOW,
                windows={name: dict(label=name, start=0.0, end=0.1, attempts=0)
                         for name in (WINDOW_FORWARD, WINDOW_RELOAD, WINDOW_ROLLBACK)},
                generations={}, anchor=dict(), receipts=[], write_rows=[], reads=[])


SCENARIOS = [
    ('pass', 'good', build_good, EXIT_PASS, None),
    ('read_tampered', 'tampered_read', build_tampered_read, EXIT_READ_MISMATCH, 'mid-2'),
    ('serial_replay', 'serial_replay', build_serial_replay, EXIT_NO_CONCURRENCY, None),
    ('empty_run', 'empty_run', build_empty_run, EXIT_NO_CONCURRENCY, None),
]

FIXTURE_FILES = {
    'pass.json': build_good,
    'tampered_read.json': build_tampered_read,
    'serial_replay.json': build_serial_replay,
    'empty_run.json': build_empty_run,
}


def emit_fixtures(directory):
    path = Path(directory)
    path.mkdir(parents=True, exist_ok=True)
    written = []
    for filename, builder in FIXTURE_FILES.items():
        target = path / filename
        target.write_text(json.dumps(builder(), ensure_ascii=False, indent=2, sort_keys=False),
                          encoding='utf-8')
        written.append(str(target))
    return written


def self_test():
    """运行全部可控场景并断言退出码与首条不符读；返回 (ok, 行列表)。"""
    lines = []
    ok = True
    for name, _file, builder, expected_code, expected_read in SCENARIOS:
        verdict = evaluate_bundle(builder())
        code = verdict['exit_code']
        first = verdict['reads']['first_mismatch']
        read_id = first['id'] if first else None
        code_ok = code == expected_code
        read_ok = (expected_read is None) or (read_id == expected_read)
        scenario_ok = code_ok and read_ok
        ok = ok and scenario_ok
        lines.append(
            f'[selftest] {name:15s} -> exit={code} (期望 {expected_code}) '
            f'first_mismatch={read_id or "-"} '
            + ('OK' if scenario_ok else 'FAIL'))
        if name == 'read_tampered' and first:
            mig = [b for b in first['expected_buckets']
                   if int(b['minute']) == ANCHOR_START + 60]
            lines.append(f'[selftest]   mid-2 预期迁桶: {mig}')
            if not mig or int(mig[0]['total']) != 7:
                ok = False
                lines.append('[selftest]   FAIL: 预期桶未复算出 total=7')
        if name in ('serial_replay', 'empty_run'):
            reasons = verdict['concurrency']['problems']
            lines.append(f'[selftest]   并发问题: {"; ".join(reasons[:4])}')
    lines.append('[selftest] 全部可控失败路径断言通过' if ok else '[selftest] 存在断言失败')
    return ok, lines
