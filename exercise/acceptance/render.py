"""现场输出：把判定结果渲染成值班员可读的中文报告。"""

import json

from exercise.acceptance import WINDOW_LABELS


def _fmt_bucket(row):
    return (f"{{area={row.get('area')!r}, minute={row.get('minute')}, "
            f"n={row.get('n')}, total={row.get('total')}}}")


def _fmt_buckets(rows, limit=None):
    if not rows:
        return '[]'
    shown = rows if limit is None else rows[:limit]
    text = '[\n' + ''.join(f'    {_fmt_bucket(r)}\n' for r in shown) + '  ]'
    if limit is not None and len(rows) > limit:
        text = text[:-2] + f', ... 共 {len(rows)} 桶\n  ]'
    return text


def render_report(bundle, verdict):
    out = []
    push = out.append
    push('=' * 72)
    push('折汞 · 切流水位验收（MercuryFold Acceptance）')
    push('=' * 72)
    push(f"运行: {verdict.get('run_id') or bundle.get('run_id')}  模式: {bundle.get('mode')}")
    push(f"入口: {bundle.get('api_base')}  声明通道: {bundle.get('writers')}")
    if verdict.get('duration_seconds') is not None:
        push(f"耗时: {verdict['duration_seconds']:.2f}s / 预算 "
             f"{verdict.get('budget_seconds') or 45:.0f}s")
    push('')

    cov = verdict['coverage']
    push('-' * 72)
    push('一、回执独立复算覆盖')
    mig = cov.get('migration')
    if mig:
        push(f"  秒59→60迁桶: sample={mig['sample']} "
             f"seq {mig['from_seq']}@{mig['from_second']}s({mig['from_area']},"
             f"minute {mig['from_minute']}) -> "
             f"seq {mig['to_seq']}@{mig['to_second']}s({mig['to_area']},"
             f"minute {mig['to_minute']})")
    else:
        push('  秒59→60迁桶: 未在回执中发现 ✗')
    push(f"  负单位写入: {cov['negative_count']} 条，例: "
         + ', '.join(f"seq={e['seq']} units={e['units']}" for e in cov['negative_examples'][:3]))
    push(f"  空 units 撤回: {cov['withdrawal_count']} 条，例: "
         + ', '.join(f"seq={e['seq']} {e['sample']}" for e in cov['withdrawal_examples'][:3]))
    push(f"  途中固定水位（pinned_mid 声明 at）: {cov['mid_waters']} "
         f"（{len(cov['mid_waters'])} 个，要求 ≥3）")
    if cov['problems']:
        for problem in cov['problems']:
            push(f'  覆盖问题: {problem} ✗')
    push('')

    conc = verdict['concurrency']
    push('-' * 72)
    push('二、并发证据（每个切换窗口至少一条重叠的成功首写往返）')
    push(f"  写入记录 {conc['write_row_count']} 条；成功首写 {conc['first_write_count']} 条；"
         f"通道 {conc['channel_count']} 个 {conc['channels']}")
    push(f"  跨通道在途重叠: {'有' if conc['cross_worker_overlap'] else '无'}")
    ex = conc.get('overlap_example')
    if ex:
        push(f"  重叠样例: worker {ex['a']['worker']} 区间 {ex['a']['t_start']}-{ex['a']['t_end']}s "
             f"× worker {ex['b']['worker']} 区间 {ex['b']['t_start']}-{ex['b']['t_end']}s")
    for name, label in WINDOW_LABELS.items():
        ev = conc['window_evidence'].get(name) or {}
        chosen = ev.get('chosen')
        op_span = ''
        if ev.get('op_start') is not None and ev.get('op_end') is not None:
            op_span = f"；控制操作 {ev['op_start']}-{ev['op_end']}s"
        push(f"  [{label}] 切换观察窗 {ev.get('window_start')}-{ev.get('window_end')}s"
             f"{op_span}；重叠首写 {ev.get('count', 0)} 条")
        if chosen:
            push(f"    保留首写证据: seq={chosen['seq']} worker={chosen['worker']} "
                 f"sample={chosen['sample']}")
            push(f"      往返 {chosen['t_start']}s -> {chosen['t_end']}s "
                 f"({chosen['duration_ms']} ms) 墙钟 {chosen.get('wall_start')} -> "
                 f"{chosen.get('wall_end')}")
        else:
            push('    没有重叠的成功首写 ✗')
    if conc['problems']:
        for problem in conc['problems']:
            push(f'  并发问题: {problem} ✗')
    push('')

    reads = verdict['reads']
    push('-' * 72)
    push(f"三、读证据按声明水位核对（共 {reads['checked_count']} 条，"
         f"水位线 {reads['checked_waters']}）")
    for rv in reads['verdicts']:
        tag = 'OK ' if rv['ok'] else 'BAD'
        gen = ''
        if rv.get('generation_diffs'):
            gen = ' 代次不符=' + json.dumps(rv['generation_diffs'], ensure_ascii=False)
        push(f"  [{tag}] #{rv['order']} {rv['id']} kind={rv['kind']} "
             f"window={rv.get('window')} lane={rv['lane']} water={rv['expected_water']} "
             f"t={rv['t_start']}-{rv['t_end']}s attempts={rv['attempts']}{gen}")
        if not rv['ok'] and rv['differences']:
            for diff in rv['differences'][:6]:
                push(f"        差异: {json.dumps(diff, ensure_ascii=False)}")

    first = reads['first_mismatch']
    if first:
        push('')
        push('!' * 72)
        push(f"第一条不符的读: {first['id']}（读序 #{first['order']}，"
             f"{first['kind']} / 窗口 {first.get('window')}）")
        push(f"  路径: {first['path']}")
        push(f"  参数: {json.dumps(first['params'], ensure_ascii=False)}")
        push(f"  声明水位: at/water={first['expected_water']}，"
             f"响应读源代次: {json.dumps(first['declared'], ensure_ascii=False)}")
        push('  按实际回执独立复算的预期桶:')
        push(_fmt_buckets(first['expected_buckets']))
        push('  该读实际带回的桶:')
        push(_fmt_buckets(first['actual_buckets']))
        push('!' * 72)

    push('')
    push('-' * 72)
    push(f"结论: {verdict['title']}")
    push(f"退出码: {verdict['exit_code']}  "
         f"（0=基线通过, 2=中途读证据被改错/拿错水位, 3=缺少并发证据）")
    if verdict['status'] == 'pass':
        push('收尾一致且中途水位逐条相符；本次验收通过。')
    elif verdict['status'] == 'read_mismatch':
        push('注意：即使收尾桶一致，中途固定水位的读已判错，签字不予通过。')
    elif verdict['status'] == 'concurrency_missing':
        push('注意：本次输入缺少真实并发证据，空跑/串行回放不能作为切流验收。')
    else:
        push('注意：验收覆盖不完整或输入有误，见上述问题。')
    push('=' * 72)
    return '\n'.join(out)


def compact_line(verdict):
    first = verdict['reads']['first_mismatch']
    payload = dict(acceptance_verdict=verdict['status'], exit_code=verdict['exit_code'],
                   run_id=verdict.get('run_id'),
                   first_mismatch=first['id'] if first else None,
                   first_mismatch_water=first['expected_water'] if first else None,
                   concurrency_ok=verdict['concurrency']['ok'],
                   coverage_ok=verdict['coverage']['ok'])
    return 'ACCEPTANCE_JSON=' + json.dumps(payload, ensure_ascii=False, sort_keys=True)
