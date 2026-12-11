import json
import sys
from time import monotonic
from uuid import uuid4

from exercise.client import START, call, catchup, inspect
from exercise.witness import at_water, p95

MINUTE = 60
HOME = START
AWAY = START + 60 * 60
DRAIN = START + 2 * 60 * 60
EDGE = START + 3 * 60 * 60
VALUES = 500
CORRECTIONS = 46
EDGE_VALUES = 20


def body(name, rev, area, second, units):
    return dict(sample=name, token=f'{name}.{rev}', expect=rev, area=area, second=second, units=units)


def send(items):
    return [dict(body=item, receipt=call('/v1/revisions', item, code=201)) for item in items]


def scenario():
    prefix = 'rank-' + uuid4().hex[:9]
    area = prefix + '-mix'
    initial = [body(f'{prefix}-s{index}', 0, area, HOME + index % MINUTE, (index * 37 % 21) - 10)
               for index in range(VALUES)]
    initial += [body(f'{prefix}-d{index}', 0, area, DRAIN + index % MINUTE, index - 2) for index in range(6)]
    initial += [body(f'{prefix}-e{index}', 0, area, EDGE + index % MINUTE, index + 1)
                for index in range(EDGE_VALUES)]
    return prefix, area, initial


def minute_of(name):
    return HOME + int(name.rsplit('s', 1)[1]) % MINUTE


def corrections(prefix, area, rows):
    """46 corrections covering: two equal-valued entries where only one is
    withdrawn, plain withdrawals, positive turned negative, zero raised to
    positive, migration into the next minute, and a bucket drained to empty.
    Each value repeats, so every duplicate counts as its own entry."""
    home = [row['body'] for row in rows if row['body']['second'] < HOME + MINUTE]
    groups = {}
    for item in home:
        groups.setdefault(item['units'], []).append(item['sample'])
    assert all(len(samples) > 1 for samples in groups.values())
    assert 0 in groups

    plan, withdrawn, taken = [], [], set()

    def take(value, count):
        names = [name for name in groups[value] if name not in taken][:count]
        taken.update(names)
        return names

    for value in sorted(groups):
        if len(withdrawn) >= 2:
            break
        keep, drop = sorted(take(value, 2))
        withdrawn.append((keep, drop))
        plan.append(body(drop, 1, area, minute_of(drop), None))

    leftover = [name for value in sorted(groups) for name in groups[value] if name not in taken]
    for name in leftover[:4]:
        plan.append(body(name, 1, area, minute_of(name), None))
        taken.add(name)

    flipped = 0
    for value in sorted(value for value in groups if value > 0):
        for name in take(value, 16 - flipped):
            plan.append(body(name, 1, area, minute_of(name), -1 - flipped % 9))
            flipped += 1

    for serial, name in enumerate(take(0, 6)):
        plan.append(body(name, 1, area, minute_of(name), 4 + serial % 3))

    moved = 0
    for value in sorted(value for value in groups if value < 0):
        for name in take(value, 12 - moved):
            plan.append(body(name, 1, area, AWAY + moved, -2 - moved % 5))
            moved += 1

    for index in range(6):
        name = f'{prefix}-d{index}'
        plan.append(body(name, 1, area, DRAIN + index % MINUTE, None))

    assert len(plan) == CORRECTIONS and flipped == 16 and moved == 12, (len(plan), flipped, moved)
    assert len(withdrawn) == 2
    return plan, withdrawn


def row_for(rows, minute):
    return next((row for row in rows if row['minute'] == minute), None)


def latest_bodies(rows, water):
    latest = {}
    for row in rows:
        if row['receipt']['seq'] <= water:
            latest[row['body']['sample']] = row['body']
    return [item for item in latest.values() if item['second'] // MINUTE == HOME // MINUTE]


def check(label, water, rows, area, expected):
    sides = {}
    for lane in ('journal', 'rollup'):
        actual = inspect(lane, area, at=water)['buckets']
        assert actual == expected, (label, lane, actual, expected)
        sides[lane] = actual
    assert sides['journal'] == sides['rollup']
    return dict(checkpoint=label, water=water, buckets=len(expected),
                n=sum(row['n'] for row in expected),
                main=row_for(expected, HOME), away=row_for(expected, AWAY))


def history(prefix, water):
    found, after, scanned = {}, 0, 0
    while after < water:
        page = call('/v1/revisions', after=after, limit=200)['rows']
        assert page, (after, water)
        for event in page:
            scanned += 1
            if event['body']['sample'].startswith(prefix):
                found[event['seq']] = event['body']
        after = page[-1]['seq']
    return [dict(body=item, receipt=dict(seq=seq)) for seq, item in found.items()], scanned


def report():
    prefix, area, initial = scenario()
    rows = send(initial)
    water0 = rows[-1]['receipt']['seq']
    catchup(water0)
    expected0 = at_water(rows, water0)
    main0, edge0, drain0 = row_for(expected0, HOME), row_for(expected0, EDGE), row_for(expected0, DRAIN)
    assert main0['n'] == VALUES and drain0['n'] == 6 and edge0['n'] == EDGE_VALUES
    assert edge0['median'] == 10 and edge0['p95'] == 19, edge0
    assert min(item['units'] for item in latest_bodies(rows, water0)) < 0
    checkpoints = [check('received', water0, rows, area, expected0)]

    plan, withdrawn = corrections(prefix, area, rows)
    latencies = []
    for serial, item in enumerate(plan):
        result = send([item])[0]
        rows.append(result)
        if serial in (0, 1, 5, 11, 27, 33, 45):
            water = result['receipt']['seq']
            catchup(water)
            checkpoints.append(check(f'correction-{serial + 1}', water, rows, area, at_water(rows, water)))
        if serial in (0, 10, 35):
            for _ in range(3):
                begin = monotonic()
                inspect('journal', area, at=result['receipt']['seq'])
                latencies.append(round((monotonic() - begin) * 1000, 3))

    water1 = rows[-1]['receipt']['seq']
    catchup(water1)
    expected1 = at_water(rows, water1)
    checkpoints.append(check('corrected', water1, rows, area, expected1))

    rewound = check('rewound', water0, rows, area, expected0)
    assert rewound['main'] == main0
    assert row_for(expected1, HOME) != main0 and row_for(expected1, DRAIN) is None
    away = row_for(expected1, AWAY)
    assert away['n'] == 12 and away['median'] < 0 and away['p95'] < 0 and away['median'] <= away['p95']
    assert row_for(expected1, EDGE) == edge0

    latest = {row['body']['sample']: row['body'] for row in rows}
    for keep, drop in withdrawn:
        assert latest[drop]['units'] is None and latest[keep]['units'] is not None, (keep, drop)
        twins = [item for item in latest.values() if item['area'] == area
                 and item['units'] == latest[keep]['units'] and item['second'] < AWAY]
        assert len(twins) >= 2, (keep, drop, latest[keep]['units'])
    flipped = [item for item in latest.values() if item['area'] == area
               and item['units'] is not None and item['units'] < 0 and item['second'] < AWAY]
    assert len(flipped) >= 16, len(flipped)

    replay, scanned = history(prefix, water1)
    assert at_water(replay, water1) == expected1
    assert at_water(replay, water0) == expected0
    read = p95(latencies)
    assert len(latencies) >= 3 and read <= 250, read
    return dict(area=area, water0=water0, water1=water1, samples=VALUES, corrections=CORRECTIONS,
                duplicate_pairs=withdrawn, drained=row_for(expected0, DRAIN)['n'],
                drained_after=row_for(expected1, DRAIN), main_received=main0,
                main_corrected=row_for(expected1, HOME), moved=away, edge=edge0,
                earlier=rewound, history_rows=len(replay), history_scanned=scanned,
                single_bucket_read_p95_ms=read, checkpoints=checkpoints)


if __name__ == '__main__':
    result = report()
    if len(sys.argv) > 1:
        result = {key: result[key] for key in sys.argv[1:]}
    print(json.dumps(result, ensure_ascii=False))
