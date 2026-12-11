"""纯逻辑验收核心：只依赖标准库。

输入是一份“验收输入” bundle（现场运行落盘或可控夹具同构），核心做三件事：

1. 从实际回执（receipts，按 seq 排列的修订正文）独立复算任意水位的分钟桶；
2. 把每条读证据按它**自己声明的水位**核对，按读的顺序报出第一条不符；
3. 核对并发证据：三个切换窗口各自是否有与窗口重叠的成功首写往返、
   是否存在跨通道的在途重叠（空跑/串行回放判失败），以及 59→60 迁桶、
   负值、撤回和至少三个中途水位的覆盖。

任何一层都不会用收尾桶的一致去覆盖中途读的错判。
"""

from collections import defaultdict

from exercise.acceptance import (
    EXIT_ERROR,
    EXIT_NO_CONCURRENCY,
    EXIT_PASS,
    EXIT_READ_MISMATCH,
    WINDOW_NAMES,
)
from exercise.acceptance.pattern import ANCHOR_START, WINDOW_END


# ---------------------------------------------------------------------------
# 独立复算：语义对齐 fold/raw_query.py 的“每样本最后一版再归桶”，但实现独立
# ---------------------------------------------------------------------------

def recompute_buckets(receipts, water, start=ANCHOR_START, end=WINDOW_END, area=None):
    """只使用 seq<=water 的回执，返回与 GET /v1/buckets 同形的桶列表。"""
    latest = {}
    for row in sorted(receipts or [], key=lambda item: int(item['seq'])):
        seq = int(row['seq'])
        if seq > int(water):
            break
        body = row.get('body') or {}
        sample = body.get('sample')
        if sample is None:
            continue
        latest[sample] = body
    aggregated = {}
    for body in latest.values():
        units = body.get('units')
        if units is None:  # 撤回：该样本当前版本不贡献
            continue
        second = int(body['second'])
        minute = (second // 60) * 60  # 与 Postgres bigint 整除一致
        if minute < int(start) or minute >= int(end):
            continue
        if area is not None and body.get('area') != area:
            continue
        key = (body.get('area'), minute)
        count, total = aggregated.get(key, (0, 0))
        aggregated[key] = (count + 1, total + int(units))
    return [
        dict(area=area_name, minute=minute, n=count, total=total)
        for (area_name, minute), (count, total) in sorted(aggregated.items())
    ]


def bucket_index(rows):
    return {(str(row['area']), int(row['minute'])): row for row in (rows or [])}


def compare_buckets(expected, actual):
    """逐桶比较，返回差异清单（空清单即一致）。"""
    expected_map = bucket_index(expected)
    actual_map = bucket_index(actual)
    differences = []
    for key in sorted(set(expected_map) | set(actual_map)):
        exp = expected_map.get(key)
        act = actual_map.get(key)
        if exp is None:
            differences.append(dict(kind='extra_bucket', area=key[0], minute=key[1],
                                    expected=None, actual=_public(act)))
            continue
        if act is None:
            differences.append(dict(kind='missing_bucket', area=key[0], minute=key[1],
                                    expected=_public(exp), actual=None))
            continue
        for field in ('n', 'total'):
            ev = int(exp[field])
            av = int(act[field])
            if ev != av:
                differences.append(dict(kind='field_mismatch', area=key[0], minute=key[1],
                                        field=field, expected=ev, actual=av))
    return differences


def _public(row):
    if not row:
        return None
    return dict(area=row.get('area'), minute=int(row['minute']),
                n=int(row['n']), total=int(row['total']))


# ---------------------------------------------------------------------------
# 覆盖核对：59→60 迁桶、负值、撤回、≥3 个中途固定水位
# ---------------------------------------------------------------------------

def check_coverage(bundle):
    receipts = bundle.get('receipts') or []
    by_sample = defaultdict(list)
    for row in sorted(receipts, key=lambda item: int(item['seq'])):
        by_sample[(row.get('body') or {}).get('sample')].append(row)

    mid_reads = [r for r in bundle.get('reads', []) if r.get('kind') == 'pinned_mid']
    mid_waters = sorted({int(r['declared']['water']) for r in mid_reads
                         if (r.get('declared') or {}).get('water') is not None})
    span_lo, span_hi = (mid_waters[0], mid_waters[-1]) if mid_waters else (None, None)

    # 被中途水位区间真正覆盖的迁桶故事：迁桶对的两条回执线都落在水位跨度内。
    all_migrations = []
    for sample, versions in by_sample.items():
        for prior, current in zip(versions, versions[1:]):
            pb = prior.get('body') or {}
            cb = current.get('body') or {}
            ps, cs = pb.get('second'), cb.get('second')
            if (isinstance(ps, int) and ps % 60 == 59 and isinstance(cs, int)
                    and cs == ps + 1):
                all_migrations.append(dict(
                    sample=sample, from_seq=int(prior['seq']), to_seq=int(current['seq']),
                    from_second=ps, to_second=cs,
                    from_minute=(ps // 60) * 60, to_minute=(cs // 60) * 60,
                    from_area=pb.get('area'), to_area=cb.get('area')))
    migration = None
    migration_covered = False
    if span_lo is not None:
        for candidate in all_migrations:
            if span_lo <= candidate['from_seq'] and candidate['to_seq'] <= span_hi:
                migration = candidate
                migration_covered = True
                break
    if migration is None and all_migrations:
        migration = all_migrations[0]

    negative_seqs = []
    negative_examples = []
    withdrawal_seqs = []
    withdrawal_examples = []
    for row in receipts:
        body = row.get('body') or {}
        seq = int(row['seq'])
        units = body.get('units')
        if isinstance(units, int) and units < 0:
            negative_seqs.append(seq)
            if len(negative_examples) < 5:
                negative_examples.append(dict(seq=seq, sample=body.get('sample'), units=units))
        if units is None:
            withdrawal_seqs.append(seq)
            if len(withdrawal_examples) < 5:
                withdrawal_examples.append(dict(seq=seq, sample=body.get('sample')))

    negative_in_span = span_lo is not None and any(span_lo <= s <= span_hi for s in negative_seqs)
    withdrawal_in_span = span_lo is not None and any(span_lo <= s <= span_hi for s in withdrawal_seqs)

    problems = []
    if migration is None:
        problems.append('回执中缺少秒59→60的跨分钟迁桶修订对')
    if not negative_seqs:
        problems.append('回执中缺少负单位写入')
    if not withdrawal_seqs:
        problems.append('回执中缺少空 units 撤回')
    if len(mid_waters) < 3:
        problems.append(f'途中固定水位只有 {len(mid_waters)} 个，要求至少 3 个')
    if mid_waters and not migration_covered:
        problems.append('中途水位区间没有完整跨过一条秒59→60迁桶对的前后回执线')
    if mid_waters and not negative_in_span:
        problems.append('中途水位区间没有覆盖任何负值回执线')
    if mid_waters and not withdrawal_in_span:
        problems.append('中途水位区间没有覆盖任何撤回回执线')

    return dict(ok=not problems, problems=problems, migration=migration,
                migration_covered=migration_covered,
                negative_count=len(negative_seqs),
                negative_examples=negative_examples,
                withdrawal_count=len(withdrawal_seqs),
                withdrawal_examples=withdrawal_examples,
                mid_waters=mid_waters)


# ---------------------------------------------------------------------------
# 并发证据核对：窗口重叠首写 + 跨通道在途重叠 + 通道数
# ---------------------------------------------------------------------------

def _is_first_write(row):
    if row.get('kind') == 'first':
        return True
    receipt = row.get('receipt') or {}
    return (row.get('replay') is False and int(row.get('rev') or receipt.get('rev') or 0) == 1
            and int(row.get('code') or 0) == 201)


def _interval(row):
    try:
        return float(row['t_start']), float(row['t_end'])
    except (KeyError, TypeError, ValueError):
        return None


def _overlaps(a_start, a_end, w_start, w_end):
    return a_start <= w_end + 1e-9 and a_end >= w_start - 1e-9


def find_window_first_writes(write_rows, w_start, w_end):
    """返回与窗口 [w_start,w_end] 重叠的成功首写证据（按重叠程度排序）。"""
    hits = []
    for index, row in enumerate(write_rows or []):
        if not _is_first_write(row):
            continue
        interval = _interval(row)
        if interval is None:
            continue
        rs, re_ = interval
        if not _overlaps(rs, re_, float(w_start), float(w_end)):
            continue
        overlap = max(0.0, min(re_, float(w_end)) - max(rs, float(w_start)))
        hits.append(dict(index=index, worker=row.get('worker'),
                         sample=row.get('sample'), seq=row.get('seq'),
                         token=row.get('token'), role=row.get('role'),
                         t_start=round(rs, 3), t_end=round(re_, 3),
                         wall_start=row.get('wall_start'), wall_end=row.get('wall_end'),
                         duration_ms=round((re_ - rs) * 1000, 1),
                         overlap_s=round(overlap, 3),
                         sentinel=bool(row.get('sentinel'))))
    hits.sort(key=lambda h: (-h['overlap_s'], h['t_start'], h['index']))
    return hits


def check_concurrency(bundle):
    rows = bundle.get('write_rows') or []
    windows = bundle.get('windows') or {}
    problems = []
    window_evidence = {}

    valid_rows = []
    for index, row in enumerate(rows):
        interval = _interval(row)
        if interval is None:
            continue
        if int(row.get('code') or 200) not in (200, 201):
            continue
        valid_rows.append((index, row, interval))

    channels = sorted({str(row.get('worker')) for _, row, _ in valid_rows
                      if row.get('worker') is not None})
    expected_writers = int(bundle.get('writers') or 0)

    # 跨通道在途重叠扫描（按开始时间排序的活跃区间）
    cross_worker_overlap = False
    overlap_example = None
    ordered = sorted(valid_rows, key=lambda item: item[2][0])
    active = []  # (start, end, worker, index)
    for index, row, (start, end) in ordered:
        active = [item for item in active if item[1] >= start - 1e-9]
        for prev_start, end_prev, worker_prev, index_prev in active:
            if str(worker_prev) != str(row.get('worker')):
                cross_worker_overlap = True
                overlap_example = dict(
                    a=dict(index=index_prev, worker=worker_prev,
                           t_start=round(prev_start, 3), t_end=round(end_prev, 3)),
                    b=dict(index=index, worker=row.get('worker'),
                           t_start=round(start, 3), t_end=round(end, 3)))
                break
        if cross_worker_overlap:
            break
        active.append((start, end, row.get('worker'), index))

    first_writes = [(index, row, iv) for index, row, iv in valid_rows if _is_first_write(row)]
    first_write_count = len(first_writes)

    if not rows:
        problems.append('没有任何写入往返记录（空跑）')
    if first_write_count == 0:
        problems.append('没有任何成功的首写（201/rev=1）记录')
    if len(channels) < 2:
        problems.append(f'只有 {len(channels)} 个写入通道 {channels}，不构成八路并发')
    if expected_writers >= 8 and len(channels) < 8:
        problems.append(f'声明 {expected_writers} 路写入，但时间记录只出现 {len(channels)} 个通道')
    if not cross_worker_overlap:
        problems.append('未发现不同写入通道之间重叠的在途往返：疑似串行回放或单线程重放')

    for name in WINDOW_NAMES:
        window = windows.get(name)
        if not window:
            problems.append(f'缺少切换窗口 {name} 的起止时刻')
            window_evidence[name] = dict(count=0, chosen=None, overlapping=[])
            continue
        try:
            w_start = float(window['start'])
            w_end = float(window['end'])
        except (KeyError, TypeError, ValueError):
            problems.append(f'窗口 {name} 缺少有效的 start/end 时刻')
            window_evidence[name] = dict(count=0, chosen=None, overlapping=[])
            continue
        hits = find_window_first_writes(rows, w_start, w_end)
        chosen = hits[0] if hits else None
        window_evidence[name] = dict(count=len(hits), chosen=chosen,
                                     overlapping=hits[:12],
                                     window_start=round(w_start, 3),
                                     window_end=round(w_end, 3),
                                     op_start=window.get('op_start'),
                                     op_end=window.get('op_end'))
        if not hits:
            problems.append(f'切换窗口 {name} 没有任何与窗口重叠的成功首写往返')

    return dict(ok=not problems, problems=problems, channels=channels,
                channel_count=len(channels), expected_writers=expected_writers,
                cross_worker_overlap=cross_worker_overlap,
                overlap_example=overlap_example, first_write_count=first_write_count,
                write_row_count=len(rows), window_evidence=window_evidence)


# ---------------------------------------------------------------------------
# 读证据核对：按每条读自己声明的水位复算
# ---------------------------------------------------------------------------

def _read_order(read, index):
    order = read.get('order')
    try:
        return (0, int(order))
    except (TypeError, ValueError):
        return (1, index)


def check_reads(bundle):
    receipts = bundle.get('receipts') or []
    bundle_window = bundle.get('window') or {}
    verdicts = []
    for index, read in enumerate(sorted(bundle.get('reads') or [],
                                        key=lambda r: _read_order(r, 0))):
        declared = read.get('declared') or {}
        params = read.get('params') or {}
        water = declared.get('water')
        start = int(params.get('start', bundle_window.get('start', ANCHOR_START)))
        end = int(params.get('end', bundle_window.get('end', WINDOW_END)))
        area = params.get('area') or bundle_window.get('area')
        expected = recompute_buckets(receipts, water, start, end, area)
        actual = read.get('buckets') or []
        differences = compare_buckets(expected, actual)

        generation_diffs = []
        expected_gen = read.get('expected_generation')
        if expected_gen:
            for key in ('lane', 'epoch', 'edition', 'query_delay_ms'):
                if key in expected_gen and declared.get(key) != expected_gen[key]:
                    generation_diffs.append(dict(field=key, expected=expected_gen[key],
                                                 actual=declared.get(key)))
        ok = not differences and not generation_diffs and water is not None
        verdicts.append(dict(
            id=read.get('id', f'read-{index}'), order=read.get('order', index),
            index=index, kind=read.get('kind'), window=read.get('window'),
            path=read.get('path'), params=params, status=read.get('status'),
            t_start=read.get('t_start'), t_end=read.get('t_end'),
            declared=declared, expected_water=water, lane=declared.get('lane'),
            ok=ok, differences=differences, generation_diffs=generation_diffs,
            expected_buckets=expected, actual_buckets=_public_rows(actual),
            attempts=read.get('attempts', 1)))
    mismatches = [v for v in verdicts if not v['ok']]
    first_mismatch = mismatches[0] if mismatches else None
    waters = sorted({int(v['expected_water']) for v in verdicts
                     if v['expected_water'] is not None})
    return dict(verdicts=verdicts, mismatches=mismatches, first_mismatch=first_mismatch,
                checked_count=len(verdicts), checked_waters=waters)


def _public_rows(rows):
    out = []
    for row in rows or []:
        try:
            out.append(_public(row))
        except (KeyError, TypeError, ValueError):
            out.append(row)
    return out


# ---------------------------------------------------------------------------
# 总判定
# ---------------------------------------------------------------------------

def evaluate_bundle(bundle):
    if not isinstance(bundle, dict):
        return _verdict('incomplete', EXIT_ERROR, ['验收输入不是 JSON 对象'], None,
                        None, None, None)
    coverage = check_coverage(bundle)
    concurrency = check_concurrency(bundle)
    reads = check_reads(bundle)

    findings = []
    findings.extend(coverage['problems'])
    findings.extend(concurrency['problems'])

    if reads['mismatches']:
        status, code = 'read_mismatch', EXIT_READ_MISMATCH
        title = '途中固定水位的读证据与回执复算不符'
    elif not concurrency['ok']:
        status, code = 'concurrency_missing', EXIT_NO_CONCURRENCY
        title = '缺少并发证据（空跑或串行回放）'
    elif not coverage['ok']:
        status, code = 'incomplete', EXIT_ERROR
        title = '验收覆盖不完整'
    else:
        status, code = 'pass', EXIT_PASS
        title = '基线通过：中途水位全部对得上，并发证据完整'

    return dict(schema=bundle.get('schema'), mode=bundle.get('mode'),
                run_id=bundle.get('run_id'), status=status, exit_code=code,
                title=title, findings=findings, coverage=coverage,
                concurrency=concurrency, reads=reads,
                duration_seconds=bundle.get('duration_seconds'),
                budget_seconds=bundle.get('budget_seconds'))


def _verdict(status, code, findings, coverage, concurrency, reads, bundle):
    return dict(schema=None, mode=None, run_id=None, status=status, exit_code=code,
                title=findings[0] if findings else status, findings=findings,
                coverage=coverage or dict(ok=False, problems=findings),
                concurrency=concurrency or dict(ok=False, problems=findings,
                                                window_evidence={}),
                reads=reads or dict(verdicts=[], mismatches=[], first_mismatch=None,
                                   checked_count=0, checked_waters=[]),
                duration_seconds=None, budget_seconds=None)
