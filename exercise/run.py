import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from uuid import uuid4

from exercise.client import START, call, catchup, edit, inspect, panel
from exercise.pattern import input_for
from exercise.witness import p95, p99, tally, windows


def writer(prefix, worker, finished):
    received = []
    i = 0
    while not finished.is_set():
        body = input_for(prefix, worker, i)
        start = monotonic()
        response = call('/v1/revisions', body, code=201)
        received.append(dict(body=body, receipt=response, start=start, end=monotonic()))
        if i % 13 == 0:
            duplicate = call('/v1/revisions', body)
            assert duplicate == dict(response, replay=True)
        i += 1
        sleep(.018)
    return received


def routed_read():
    return call('/v1/buckets', start=START, end=START + 480)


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


def quantile_crosscheck(prefix, water):
    """Read the same water from both lanes and check quantiles near a switch."""
    lanes, latency = {}, []
    for lane in ('journal', 'rollup'):
        for _ in range(6):
            begin = monotonic()
            lanes[lane] = inspect(lane, at=water)['buckets']
            latency.append(round((monotonic() - begin) * 1000, 3))
    ours = [row for row in lanes['journal'] if row['area'].startswith(prefix)]
    assert ours and ours == [row for row in lanes['rollup'] if row['area'].startswith(prefix)]
    for row in ours:
        assert row['median'] is not None and row['p95'] is not None
        assert row['median'] <= row['p95']
    read = p95(latency)
    assert read <= 250, read
    return len(ours), read


def run(workers):
    prefix = 'band-' + uuid4().hex[:10]
    initial = edit(hold=False, max_lag=32, query_delay_ms=380)
    stopped = Event()
    marks = {}
    with ThreadPoolExecutor(max_workers=workers + 1) as pool:
        writing = [pool.submit(writer, prefix, worker, stopped) for worker in range(workers)]
        try:
            sleep(.7)
            long_read = pool.submit(routed_read)
            sleep(.08)
            start = monotonic()
            shifted = handoff()
            marks['switch_out'] = (start, monotonic())
            sleep(.06)
            start = monotonic()
            settings = edit(query_delay_ms=0)
            marks['reload'] = (start, monotonic())
            pinned = long_read.result()
            assert pinned['lane'] == initial['lane'] and pinned['edition'] == initial['edition']
            visible = routed_read()
            assert visible['lane'] == shifted['lane'] and visible['edition'] == settings['edition']
            sleep(.55)
            start = monotonic()
            restored = handoff()
            marks['switch_back'] = (start, monotonic())
            assert restored['lane'] == initial['lane']
            sleep(.45)
        finally:
            stopped.set()
        confirmed = [row for future in writing for row in future.result()]
    wires = [row['receipt']['seq'] for row in confirmed]
    assert len(wires) == len(set(wires))
    water = max(wires)
    state = catchup(water)
    expected = tally(confirmed)
    sides = {}
    for lane in ('journal', 'rollup'):
        rows = inspect(lane, at=water)['buckets']
        ours = [row for row in rows if row['area'] in {f'{prefix}-high', f'{prefix}-low'}]
        assert ours == expected, (ours, expected)
        sides[lane] = ours
    received = set()
    after = min(wires) - 1
    while after < water:
        page = call('/v1/revisions', after=after, limit=200)['rows']
        for event in page:
            if event['body']['sample'].startswith(prefix):
                received.add((event['seq'], event['body']['token']))
        after = page[-1]['seq']
    assert received == {(row['receipt']['seq'], row['body']['token']) for row in confirmed}
    latency = p99(confirmed)
    assert latency <= 350, latency
    shared, read_ms = quantile_crosscheck(prefix, water)
    return dict(writers=workers, ack=len(confirmed), verified_replays=sum((int(row['body']['sample'].rsplit('-',1)[-1]) * 4 +
                                      row['body']['expect']) % 13 == 0 for row in confirmed),
                water=water, client_p99_ms=latency, overlap=windows(confirmed, marks),
                old_read={key:pinned[key] for key in ('lane','water','epoch','edition','query_delay_ms')},
                new_read={key:visible[key] for key in ('lane','water','epoch','edition','query_delay_ms')},
                buckets=sides, final_lag=state['source_water'] - state['rollup_water'],
                first_request_errors=0, duplicate_sequences=0, missing_receipts=0,
                p95_read_ms=read_ms, quantile_buckets=shared), confirmed, marks


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='运行独立并发采样与读源交接')
    parser.add_argument('--writers', type=int, choices=range(2,13), default=8)
    parser.add_argument('--trace', type=Path, help='保存客户端回执和操作起止时刻')
    args = parser.parse_args()
    evidence, events, marks = run(args.writers)
    if args.trace:
        args.trace.write_text(json.dumps(dict(receipts=events, windows=marks)), encoding='utf-8')
    print(json.dumps(evidence, ensure_ascii=False))
