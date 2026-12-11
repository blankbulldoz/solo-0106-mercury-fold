from time import monotonic, sleep

from fold import raw_query, roll_query
from fold.errors import ClientGone, Reject
from fold.revisions import water
from fold.settings import settings
from fold.waiting import POLL_INTERVAL_MS, registry


def lane_water(stores, lane):
    """Durable water line of one read lane, read in a short-lived transaction."""
    if lane == 'journal':
        with stores.journal.connection() as db:
            return water(db)
    with stores.rollup.connection() as db:
        return roll_query.cursor(db)['water']


def request(stores, window, at, minimum, pinned=None, wait_ms=0, watch=None):
    """Serve one bucket read.

    The route row (lane, epoch, edition and the debug read delay) is snapshotted
    at acceptance. A waiting request keeps watching that pinned lane's durable
    water line: later route switches or settings reloads can never substitute a
    different report for this request. When the declared budget expires with the
    level still missing, the observed water is carried back in a 425.
    """
    if at is not None and at < minimum:
        raise Reject(400, 'water_below_minimum')
    with stores.journal.connection() as source:
        route = settings(source)
        if pinned:
            route = dict(route, lane=pinned)
    lane = route['lane']
    required = at if at is not None else minimum

    available = lane_water(stores, lane)
    waited_ms = 0
    if required > available and wait_ms > 0:
        wid = registry.begin(lane, required, wait_ms)
        started = monotonic()
        deadline = started + wait_ms / 1000
        outcome = 'canceled'
        try:
            while True:
                if watch is not None and watch():
                    raise ClientGone()
                now = monotonic()
                if now >= deadline:
                    observed = lane_water(stores, lane)
                    waited_ms = round((monotonic() - started) * 1000, 1)
                    outcome = 'timed_out'
                    raise Reject(425, 'water_pending', water=observed, required=required,
                                 lane=lane, epoch=route['epoch'], edition=route['edition'],
                                 query_delay_ms=route['query_delay_ms'],
                                 wait_ms=wait_ms, waited_ms=waited_ms, timed_out=True)
                sleep(min(POLL_INTERVAL_MS / 1000, deadline - monotonic()))
                available = lane_water(stores, lane)
                if available >= required:
                    waited_ms = round((monotonic() - started) * 1000, 1)
                    outcome = 'fulfilled'
                    break
        finally:
            registry.end(wid, outcome)

    if required > available:
        # No wait budget (or wait disabled): preserve the historical immediate
        # 425 contract, including the lane/epoch the request was accepted on.
        raise Reject(425, 'water_pending', water=available, required=required,
                     lane=lane, epoch=route['epoch'], edition=route['edition'],
                     query_delay_ms=route['query_delay_ms'],
                     wait_ms=wait_ms, waited_ms=waited_ms)

    selected = available if at is None else at
    # The debug delay belongs to the settings edition captured at acceptance;
    # a reload landing mid-wait must not change this request's pacing.
    sleep(route['query_delay_ms'] / 1000)
    if lane == 'journal':
        with stores.journal.connection() as db:
            rows = raw_query.buckets(db, selected, *window)
    else:
        with stores.rollup.connection() as db:
            rows = roll_query.buckets(db, selected, *window)
    return dict(lane=lane, epoch=route['epoch'], edition=route['edition'],
                query_delay_ms=route['query_delay_ms'], water=selected, buckets=rows,
                wait_ms=wait_ms, waited_ms=waited_ms)
