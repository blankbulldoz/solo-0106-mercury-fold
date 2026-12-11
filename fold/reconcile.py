"""Two-watermark bucket change ledger (水位对照).

复核场景：同一个 ``(area, minute)`` 分钟桶在两个交班水位 ``from`` / ``to``
（全局回执号，区间左闭右开为 ``(from, to]``）之间的全部采样变动。

聚合报表只给两端的 ``n`` / ``total``，因此“撤一条 9、补一条 9”这类
条数与总数都不变的换样会被漏掉。本模块按回执顺序重放区间内每条修订的
``previous -> body``，把每条修订对目标桶的作用归因为：

* ``enter``     进桶：旧版本不在目标桶，新版本在目标桶（新登记 / 从别的桶迁入 / 迁出后迁回）；
* ``leave``     出桶：旧版本在目标桶，新版本不在（跨分钟/跨区迁走，或撤回空单位值）；
* ``change``    留桶改值：新旧版本同属目标桶但有符号单位数变化；
* ``unchanged`` 留桶同值：新旧版本同属目标桶且单位数相同（零增量，仍保留回执身份）；
* ``outside``   与目标桶无关：两端都不在目标桶（区间内的无关桶/无关区噪声）。

每条入账记录都带 ``seq`` / ``rev`` / ``sample`` / ``token`` / ``digest``，
可直接与 ``GET /v1/revisions`` 回执链对读。把 ``from`` 端桶快照加上入账
增量按回执顺序累加，必须重算出 ``to`` 端桶的条数和总数。
"""

import hashlib
import json
from datetime import datetime, timezone

from fold import raw_query, roll_query
from fold.errors import Reject
from fold.revisions import water
from fold.settings import settings
from fold.validation import MAX_SEC, identifier, integer

ENTER = 'enter'
LEAVE = 'leave'
CHANGE = 'change'
UNCHANGED = 'unchanged'
OUTSIDE = 'outside'

AFFECTING_ACTIONS = (ENTER, LEAVE, CHANGE, UNCHANGED)
ALL_ACTIONS = AFFECTING_ACTIONS + (OUTSIDE,)


def minute_of(second):
    return int(second) // 60 * 60


def placement(payload):
    """Return the ``(area, minute)`` bucket a normalized revision body lands in.

    A withdrawn body carries ``units is None`` and contributes to no bucket.
    ``previous`` rows are the compact ``current()`` projection but contain the
    same area/second/units fields needed here.
    """
    if not isinstance(payload, dict):
        return None
    if payload.get('units') is None:
        return None
    area = payload.get('area')
    second = payload.get('second')
    if area is None or second is None:
        return None
    return area, minute_of(second)


def side(payload):
    """Compact, JSON-safe view of one version's bucket-relevant fields."""
    if not isinstance(payload, dict):
        return None
    second = payload.get('second')
    return dict(area=payload.get('area'),
                minute=None if second is None else minute_of(second),
                second=second,
                units=payload.get('units'))


def classify(previous, body, area, minute):
    """Classify one revision row's effect on the fixed target bucket."""
    old_place = placement(previous)
    new_place = placement(body)
    old_in = old_place == (area, minute)
    new_in = new_place == (area, minute)

    if old_in and new_in:
        action = CHANGE if previous.get('units') != body.get('units') else UNCHANGED
        reason = 'value' if action == CHANGE else 'same'
    elif new_in and not old_in:
        action = ENTER
        if old_place is None:
            reason = 'reregister' if isinstance(previous, dict) and previous.get('units') is None else 'register'
        else:
            reason = 'move_in'
    elif old_in and not new_in:
        action = LEAVE
        reason = 'withdraw' if body.get('units') is None else 'move_out'
    else:
        action = OUTSIDE
        reason = 'unrelated'

    delta_n = int(new_in) - int(old_in)
    delta_total = (body.get('units') if new_in else 0) - (previous.get('units') if old_in else 0)
    return dict(action=action, reason=reason, old_in=old_in, new_in=new_in,
                delta_n=delta_n, delta_total=int(delta_total))


def make_entry(row, area, minute):
    body = row['body']
    previous = row['previous']
    verdict = classify(previous, body, area, minute)
    return dict(
        seq=row['seq'],
        rev=row['rev'],
        sample=body['sample'],
        token=body['token'],
        digest=row['digest'],
        action=verdict['action'],
        reason=verdict['reason'],
        before=side(previous),
        after=side(body),
        delta_n=verdict['delta_n'],
        delta_total=verdict['delta_total'],
    )


def ledger_digest(entries):
    """Stable identity+attribution fingerprint for cross-run comparison."""
    core = [dict(seq=e['seq'], rev=e['rev'], sample=e['sample'], token=e['token'],
                 digest=e['digest'], action=e['action'], reason=e['reason'],
                 delta_n=e['delta_n'], delta_total=e['delta_total']) for e in entries]
    payload = json.dumps(core, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()


def fetch_rows(db, from_water, to_water):
    return db.execute('''SELECT seq, rev, body, previous, digest FROM revisions
                          WHERE seq > %s AND seq <= %s ORDER BY seq''',
                      (from_water, to_water)).fetchall()


def bucket_snapshot(db, lane, water, area, minute):
    """Endpoint bucket state at one watermark through the selected read lane."""
    start, end = minute, minute + 60
    if lane == 'rollup':
        rows = roll_query.buckets(db, water, area, start, end)
    else:
        rows = raw_query.buckets(db, water, area, start, end)
    for row in rows:
        if row['area'] == area and row['minute'] == minute:
            return dict(area=area, minute=minute, n=row['n'], total=row['total'])
    return dict(area=area, minute=minute, n=0, total=0)


def parse_params(params):
    if 'area' not in params:
        raise Reject(400, 'area_required')
    area = identifier(params['area'])
    if 'minute' not in params:
        raise Reject(400, 'minute_required')
    minute = integer(params['minute'], 0, MAX_SEC - 60)
    if minute % 60:
        raise Reject(400, 'minute_edges_required')
    if 'from' not in params or 'to' not in params:
        raise Reject(400, 'water_lines_required')
    from_water = integer(params['from'], 0, 10**18)
    to_water = integer(params['to'], 0, 10**18)
    if from_water > to_water:
        raise Reject(400, 'water_order', **{'from': from_water, 'to': to_water})
    lane = params.get('lane')
    if lane is not None and lane not in ('journal', 'rollup'):
        raise Reject(400, 'invalid_lane')
    return area, minute, from_water, to_water, lane


def request(stores, params):
    area, minute, from_water, to_water, wanted_lane = parse_params(params)
    with stores.journal.connection() as source:
        route = settings(source)
        lane = wanted_lane or route['lane']
        if lane == 'journal':
            available = water(source)
        else:
            with stores.rollup.connection() as replica:
                available = roll_query.cursor(replica)['water']
        if to_water > available:
            raise Reject(425, 'water_pending', water=available, required=to_water,
                         lane=lane, epoch=route['epoch'])
        rows = fetch_rows(source, from_water, to_water)
        if lane == 'journal':
            from_bucket = bucket_snapshot(source, 'journal', from_water, area, minute)
            to_bucket = bucket_snapshot(source, 'journal', to_water, area, minute)
        else:
            with stores.rollup.connection() as replica:
                from_bucket = bucket_snapshot(replica, 'rollup', from_water, area, minute)
                to_bucket = bucket_snapshot(replica, 'rollup', to_water, area, minute)

    entries = [make_entry(row, area, minute) for row in rows]
    ledger = [e for e in entries if e['action'] != OUTSIDE]
    outside = [dict(seq=e['seq'], sample=e['sample'], token=e['token'], digest=e['digest'],
                    action=e['action'], reason=e['reason'],
                    before=e['before'], after=e['after'])
               for e in entries if e['action'] == OUTSIDE]

    delta_n = sum(e['delta_n'] for e in ledger)
    delta_total = sum(e['delta_total'] for e in ledger)
    recomputed_n = from_bucket['n'] + delta_n
    recomputed_total = from_bucket['total'] + delta_total
    recompute_ok = (recomputed_n == to_bucket['n']
                    and recomputed_total == to_bucket['total'])

    summary = {action: 0 for action in ALL_ACTIONS}
    for entry in entries:
        summary[entry['action']] += 1
    summary['ledger_rows'] = len(entries)
    summary['affecting_rows'] = len(ledger)

    return dict(
        area=area,
        minute=minute,
        minute_utc=datetime.fromtimestamp(minute, timezone.utc).isoformat(),
        **{'from': from_water, 'to': to_water},
        lane=lane,
        epoch=route['epoch'],
        edition=route['edition'],
        from_bucket=from_bucket,
        to_bucket=to_bucket,
        delta=dict(n=delta_n, total=delta_total),
        recompute=dict(
            from_n=from_bucket['n'], from_total=from_bucket['total'],
            delta_n=delta_n, delta_total=delta_total,
            recomputed_n=recomputed_n, recomputed_total=recomputed_total,
            to_n=to_bucket['n'], to_total=to_bucket['total'],
            ok=recompute_ok,
        ),
        summary=summary,
        ledger_digest=ledger_digest(ledger),
        entries=ledger,
        outside=outside,
    )


def canonical_core(result):
    """Stable identity/attribution core used for two-run consistency diffs."""
    return dict(
        area=result['area'], minute=result['minute'],
        **{'from': result['from'], 'to': result['to']},
        ledger_digest=result['ledger_digest'],
        from_bucket=result['from_bucket'], to_bucket=result['to_bucket'],
        delta=result['delta'], recompute=result['recompute'], summary=result['summary'],
        entries=[dict(seq=e['seq'], rev=e['rev'], sample=e['sample'], token=e['token'],
                      digest=e['digest'], action=e['action'], reason=e['reason'],
                      before=e['before'], after=e['after'],
                      delta_n=e['delta_n'], delta_total=e['delta_total'])
                 for e in result['entries']],
    )
