import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from math import ceil
from threading import Event
from time import monotonic, sleep
from uuid import uuid4

from exercise.client import START, call, catchup, edit, panel, until

PAGE = 25
SEED = 240
MINUTE = START - START % 60


def seed_body(prefix, i):
    return dict(sample=f'{prefix}-{i:03d}', token=f'{prefix}.{i}', expect=0,
                area=prefix, second=MINUTE + i % 60, units=(i % 9) - 4)


def move_body(prefix, i):
    return dict(sample=f'{prefix}-{i:03d}', token=f'{prefix}.{i}.out', expect=1,
                area=prefix, second=MINUTE + 60 + i % 60, units=(i % 9) - 4)


def withdraw_body(prefix, i):
    return dict(sample=f'{prefix}-{i:03d}', token=f'{prefix}.{i}.gone', expect=1,
                area=prefix, second=MINUTE + i % 60, units=None)


def seed_worker(prefix, worker):
    written = []
    for k in range(SEED // 8):
        i = worker * (SEED // 8) + k
        body = seed_body(prefix, i)
        receipt = call('/v1/revisions', body, code=201)
        written.append(dict(body=body, seq=receipt['seq'], rev=receipt['rev']))
    return written


def noise(prefix, worker, stopped):
    i = 0
    while not stopped.is_set():
        name = f'{prefix}-hum-{worker}-{i}'
        call('/v1/revisions', dict(sample=name, token=f'{name}.0', expect=0,
                                   area=f'{prefix}-hum', second=MINUTE + i % 60,
                                   units=(i % 7) - 3), code=201)
        i += 1
        sleep(.03)


def handoff():
    for _ in range(15):
        current = panel()
        target = 'rollup' if current['route']['lane'] == 'journal' else 'journal'
        proof = call('/v1/proofs', {'at': current['rollup_water']}, code=201)
        assert proof['passed']
        action = dict(lane=target, epoch=current['route']['epoch'], certificate=proof['id'])
        try:
            return call('/v1/route', action)
        except RuntimeError as error:
            if 'certificate_too_old' not in str(error):
                raise
    raise RuntimeError('Could not obtain current proof at this load')


def page(code=200, **params):
    return call('/v1/bucket/samples', code=code, **params)


def follow(pages):
    while pages[-1]['next'] is not None:
        pages.append(page(page=pages[-1]['next']))
    return pages


def unpack(pages):
    water = pages[0]['water']
    assert all(p['water'] == water for p in pages)
    return ([row for p in pages for row in p['rows']],
            [len(p['rows']) for p in pages],
            [p['lane'] for p in pages])


def expected(writes, water, area, minute):
    latest = {}
    for row in sorted(writes, key=lambda item: item['seq']):
        if row['seq'] <= water:
            latest[row['body']['sample']] = row
    rows = [dict(sample=name, rev=row['rev'], units=row['body']['units'])
            for name, row in latest.items()
            if row['body']['units'] is not None and row['body']['area'] == area
            and row['body']['second'] // 60 * 60 == minute]
    return sorted(rows, key=lambda item: item['sample'])


def p95(durations):
    return sorted(durations)[ceil(len(durations) * .95) - 1]


def measure(params, repeats):
    durations = []
    for _ in range(repeats):
        start = monotonic()
        first = page(**params)
        durations.append((monotonic() - start) * 1000)
        start = monotonic()
        page(page=first['next'])
        durations.append((monotonic() - start) * 1000)
    return p95(durations)


def run():
    prefix = 'drill-' + uuid4().hex[:8]
    initial = panel()['route']['lane']
    edit(hold=False, max_lag=32, query_delay_ms=0)
    if initial != 'journal':
        handoff()
    writes = []

    def submit(body):
        receipt = call('/v1/revisions', body, code=201)
        writes.append(dict(body=body, seq=receipt['seq'], rev=receipt['rev']))

    with ThreadPoolExecutor(max_workers=8) as pool:
        for written in pool.map(lambda worker: seed_worker(prefix, worker), range(8)):
            writes.extend(written)
    for i in (0, 1):
        submit(move_body(prefix, i))
    submit(withdraw_body(prefix, 2))
    water = max(row['seq'] for row in writes)
    catchup(water)

    stopped = Event()
    pool = ThreadPoolExecutor(max_workers=8)
    hum = [pool.submit(noise, prefix, worker, stopped) for worker in range(8)]
    try:
        pages = [page(area=prefix, minute=MINUTE, at=water, limit=PAGE)]
        assert pages[0]['water'] == water and pages[0]['lane'] == 'journal' and pages[0]['next']
        handoff()
        pages.append(page(page=pages[-1]['next']))
        pages.append(page(page=pages[-1]['next']))
        for i in (3, 4):
            submit(move_body(prefix, i))
        submit(withdraw_body(prefix, 5))
        pages.append(page(page=pages[-1]['next']))
        handoff()
        rows, sizes, lanes = unpack(follow(pages))

        want = expected(writes, water, prefix, MINUTE)
        assert rows == want and len(rows) == SEED - 3
        full, rest = divmod(len(want), PAGE)
        assert sizes == [PAGE] * full + ([rest] if rest else [])
        assert len(set(lanes)) == 2 and lanes[0] == 'journal' and lanes[-1] == 'journal'
        tally = Counter(row['units'] for row in rows)
        zeros, shared = tally[0], max(tally.values())
        assert zeros > 0 and shared > 1
        names = {row['sample'] for row in rows}
        assert f'{prefix}-000' not in names and f'{prefix}-002' not in names
        assert f'{prefix}-003' in names and f'{prefix}-005' in names
        total = sum(row['units'] for row in rows)
        aggregate = call('/v1/buckets', area=prefix, start=MINUTE, end=MINUTE + 60, at=water)['buckets']
        assert aggregate == [dict(area=prefix, minute=MINUTE, n=len(rows), total=total)]

        edit(hold=True)
        try:
            until(panel, lambda state: state['source_water'] - state['rollup_water'] >= 2)
            pinned = page(area=prefix, minute=MINUTE, limit=PAGE)
            later = pinned['water']
            assert later > panel()['rollup_water']
            handoff()
            stalled = page(code=425, page=pinned['next'])
            assert stalled['code'] == 'water_pending'
            assert stalled['required'] == later and stalled['water'] < later
            assert stalled['page'] == pinned['next']
        finally:
            edit(hold=False)
        catchup(later)
        resumed = page(page=pinned['next'])
        assert resumed['water'] == later and resumed['lane'] == 'rollup'
        rows2, sizes2, lanes2 = unpack(follow([pinned, resumed]))
        assert rows2 == expected(writes, later, prefix, MINUTE)
        assert len(rows2) == SEED - 6
        assert lanes2[0] == 'journal' and set(lanes2[1:]) == {'rollup'}

        rollup_p95 = measure(dict(area=prefix, minute=MINUTE, at=later, limit=PAGE), 30)
        handoff()
        journal_p95 = measure(dict(area=prefix, minute=MINUTE, at=later, limit=PAGE), 30)
        assert rollup_p95 <= 250 and journal_p95 <= 250, (rollup_p95, journal_p95)
        stable = page(area=prefix, minute=MINUTE, at=water, limit=PAGE)
        assert stable['rows'] == pages[0]['rows'] and stable['water'] == water
    finally:
        stopped.set()
        pool.shutdown()
        for future in hum:
            future.result()
    if panel()['route']['lane'] != initial:
        handoff()
    return dict(writers=8, seeded=SEED, page_size=PAGE, pinned_water=water,
                pages=sizes, lanes=lanes, rows=len(rows), total=total, zeros=zeros,
                shared_value_rows=shared, moved_out=4, withdrawn=2,
                aggregate=dict(n=len(rows), total=total), aggregate_match=True,
                pending=dict(water=stalled['water'], required=stalled['required'],
                             page_kept=stalled['page'] == pinned['next']),
                second_water=later, second_rows=len(rows2), second_pages=sizes2,
                rollup_p95_ms=round(rollup_p95, 2), journal_p95_ms=round(journal_p95, 2),
                stable_first_page=stable['rows'] == pages[0]['rows'],
                final_lag=panel()['source_water'] - panel()['rollup_water'])


if __name__ == '__main__':
    print(json.dumps(run(), ensure_ascii=False))
