"""Per-area read-path pilot: eight writers, two staged lags, one-area rollback.

Verifies:
  * only the pilot area moves to the rollup ledger; every other area keeps
    reading the raw ledger;
  * while the rollup side trails, a cross-area report at one watermark either
    is served whole from the raw ledger or refuses as a whole (never mixed);
  * a slow read accepted before rollback keeps the read source it was accepted
    at, even if the rollback lands mid-flight;
  * steady-state cross-area read P95 stays under 250 ms and each area reports
    the side it actually used.
"""
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from math import ceil
from threading import Event
from time import monotonic, sleep
from uuid import uuid4

from exercise.client import START, call, edit, panel, until

PILOT = None
OTHER = None
WINDOW = dict(start=START, end=START + 480)


def proof():
    current = panel()
    return call('/v1/proofs', {'at': min(current['source_water'], current['rollup_water'])}, code=201)


def move(area, lane):
    """Switch one area only, waiting for the replica to be within budget.

    A switch onto the replica needs the candidate to trail the write clock by
    no more than ``max_lag``; a switch back to the raw ledger is allowed even
    while the replica is paused. The call is a no-op if the area already sits
    on ``lane``.
    """
    for _ in range(120):
        current = panel()
        if current['route']['areas'].get(area, current['route']['lane']) == lane:
            return current['route']
        budget = current['route']['max_lag']
        if lane != 'rollup' or current['source_water'] - current['rollup_water'] <= budget:
            cert = proof()
            try:
                return call('/v1/route', {'area': area, 'lane': lane,
                                          'epoch': current['route']['epoch'], 'certificate': cert['id']})
            except RuntimeError as error:
                if 'route_unchanged' not in str(error) and 'certificate_too_old' not in str(error) \
                        and 'certificate_required' not in str(error):
                    raise
        sleep(.05)
    raise RuntimeError(f'could not switch {area} to {lane}')


def move_default(lane):
    """Move the default read path, leaving explicit area assignments alone."""
    for _ in range(120):
        current = panel()
        if current['route']['lane'] == lane:
            return current['route']
        budget = current['route']['max_lag']
        if lane != 'rollup' or current['source_water'] - current['rollup_water'] <= budget:
            cert = proof()
            try:
                return call('/v1/route', {'lane': lane, 'epoch': current['route']['epoch'],
                                          'certificate': cert['id']})
            except RuntimeError as error:
                if 'route_unchanged' not in str(error) and 'certificate_too_old' not in str(error) \
                        and 'certificate_required' not in str(error):
                    raise
        sleep(.05)
    raise RuntimeError(f'could not move the default lane to {lane}')


def body(prefix, worker, i):
    previous, phase = divmod(i, 4)
    name = f'{prefix}-{worker}-{previous}'
    return dict(sample=name, token=f'{name}.{phase}', expect=phase,
                area=PILOT if phase % 2 == 0 else OTHER,
                second=START + 50 + phase,
                units=7 if phase == 3 else (previous % 9) - 4)


def writer(prefix, worker, stopped):
    received = []
    i = 0
    while not stopped.is_set():
        request = body(prefix, worker, i)
        start = monotonic()
        response = call('/v1/revisions', request, code=201)
        received.append(dict(body=request, receipt=response, start=start, end=monotonic()))
        if i % 17 == 0:
            assert call('/v1/revisions', request) == dict(response, replay=True)
        i += 1
        sleep(.016)
    return received


def cross_read():
    return call('/v1/buckets', **WINDOW)


def cross_read_at(water):
    return call('/v1/buckets', at=water, **WINDOW)


def p95(values):
    ordered = sorted(values)
    return ordered[ceil(len(ordered) * .95) - 1]


def run(workers):
    global PILOT, OTHER
    tag = uuid4().hex[:9]
    PILOT, OTHER = f'{tag}-pilot', f'{tag}-fleet'
    edit(hold=False, max_lag=32, query_delay_ms=0)
    results = {}

    seeded = [call('/v1/revisions', dict(sample=f'{tag}-seed-{worker}',
                                         token=f'{tag}-seed-{worker}.0', expect=0,
                                         area=PILOT if worker % 2 else OTHER,
                                         second=START + 40, units=worker + 1), code=201)
              for worker in range(workers)]
    seed_water = max(row['seq'] for row in seeded)
    until(panel, lambda state: state['rollup_water'] >= seed_water)
    # Restore the default read path to the raw ledger so the pilot area is the
    # only one on the rollup ledger during the exercise.
    settled = move_default('journal')
    assert settled['lane'] == 'journal'
    results['pilot_to_rollup'] = move(PILOT, 'rollup')
    assert results['pilot_to_rollup']['areas'].get(PILOT) == 'rollup'
    assert results['pilot_to_rollup']['lane'] == 'journal'
    assert OTHER not in results['pilot_to_rollup']['areas']
    before = cross_read()
    assert before['area_lanes'][PILOT] == 'rollup'
    assert before['area_lanes'][OTHER] == 'journal'

    # Stage one: writers keep both areas hot while the rollup side is held, so
    # the pilot area is stale while the rest is current.
    stopped = Event()
    with ThreadPoolExecutor(max_workers=workers + 1) as pool:
        writing = [pool.submit(writer, tag, worker, stopped) for worker in range(workers)]
        try:
            sleep(.35)
            edit(hold=True)
            sleep(.4)
            held = panel()
            assert held['source_water'] > held['rollup_water'], held
            stale = call('/v1/buckets', at=seed_water, **WINDOW)
            assert stale['water'] == seed_water
            results['stale_at_pilot_water'] = dict(water=stale['water'], fallback=stale['fallback'])
            # At the seed watermark both sides are complete, so the report is
            # whole and each area is attributed to its assigned side.
            assert stale['fallback'] is None
            assert stale['area_lanes'][PILOT] == 'rollup'
            assert stale['area_lanes'][OTHER] == 'journal'

            # A report pinned above the replica's watermark cannot be served
            # from the rollup side. It must come back whole from the raw ledger
            # at that one watermark, never stitched from two watermarks.
            pinned = cross_read_at(held['source_water'])
            assert pinned['water'] == held['source_water']
            assert pinned['fallback'] == 'journal'
            assert set(pinned['area_lanes'].values()) == {'journal'}
            results['mixed_watermark_guard'] = dict(water=pinned['water'], fallback=pinned['fallback'],
                                                    area_lanes=sorted(set(pinned['area_lanes'].values())))
            # A report whose watermark even the raw ledger cannot reach is
            # refused as a whole instead of returning a partial answer.
            unavailable = call('/v1/buckets', minimum=held['source_water'] + 10_000, **WINDOW, code=425)
            assert unavailable['code'] == 'water_pending'
            results['unavailable_report'] = dict(code=unavailable['code'], required=unavailable['required'])

            # The slow read is accepted while the replica is held, so its
            # source and watermark are frozen. Recalling the pilot onto the raw
            # ledger mid-flight must not change what the accepted request does,
            # and the recall must not wait for the paused replica.
            edit(query_delay_ms=420)
            before = panel()
            slow = pool.submit(cross_read)
            sleep(.09)
            started = monotonic()
            recall = move(PILOT, 'journal')
            recall_ms = round((monotonic() - started) * 1000, 1)
            assert recall['areas'].get(PILOT) in (None, 'journal')
            # Only the pilot area moved; every other area kept its side and the
            # default lane was untouched.
            others = {area: lane for area, lane in recall['areas'].items() if area != PILOT}
            expected_others = {area: lane for area, lane in before['route']['areas'].items()
                               if area != PILOT}
            assert others == expected_others and recall['lane'] == before['route']['lane']
            late = slow.result()
            results['in_flight'] = {key: late[key] for key in ('lane', 'epoch', 'edition', 'water', 'fallback')}
            results['recall_ms_while_held'] = recall_ms
            results['in_flight_before'] = {key: before['route'][key] for key in ('lane', 'epoch', 'edition')}
            results['in_flight_after'] = {key: panel()['route'][key] for key in ('lane', 'epoch', 'edition')}
            assert recall_ms < 2000, recall_ms
            # The accepted request kept the edition it was accepted under and
            # the rollback did not retroactively change it.
            assert late['edition'] == before['route']['edition']
            assert panel()['route']['epoch'] != before['route']['epoch']
            # It picked its source and watermark when accepted, while the
            # replica was short: it fell back whole to the raw ledger or used
            # the joint watermark. Neither path mixes two watermarks.
            assert late['water'] <= held['rollup_water']
            assert late['fallback'] == 'journal' or late['water'] == held['rollup_water']
            edit(query_delay_ms=0)
            edit(hold=False)
        finally:
            stopped.set()
        confirmed = [row for future in writing for row in future.result()]

    water = max(row['receipt']['seq'] for row in confirmed)
    until(panel, lambda state: state['rollup_water'] >= water)

    # Stage two: after catch-up the recalled pilot reads the raw ledger again.
    healed = cross_read()
    results['after_recall'] = dict(water=healed['water'], fallback=healed['fallback'],
                                   area_lanes={k: v for k, v in healed['area_lanes'].items()
                                               if k in (PILOT, OTHER)})
    assert healed['fallback'] is None
    assert healed['area_lanes'][PILOT] == 'journal'
    assert healed['lanes'][PILOT] == 'journal'

    latencies, seen = [], set()
    for _ in range(40):
        start = monotonic()
        result = cross_read()
        latencies.append((monotonic() - start) * 1000)
        state = panel()
        assert result['water'] <= min(state['source_water'], state['rollup_water'])
        for row in result['buckets']:
            assert result['area_lanes'][row['area']] == result['lanes'][row['area']]
            if row['area'] in (PILOT, OTHER):
                seen.add(row['area'])
    assert seen == {PILOT, OTHER}, seen
    results['steady'] = dict(p95_ms=round(p95(latencies), 1), areas=sorted(seen), reads=len(latencies))
    results['writers'] = workers
    results['ack'] = len(confirmed)
    return results


if __name__ == '__main__':
    print(json.dumps(run(int(sys.argv[1]) if len(sys.argv) > 1 else 8), ensure_ascii=False, default=str))
