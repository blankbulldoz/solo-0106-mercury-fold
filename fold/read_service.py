from time import sleep

from fold import raw_query, roll_query
from fold.errors import Reject
from fold.revisions import water
from fold.routing import lane_for
from fold.settings import settings

SOURCES = {'journal': raw_query.buckets, 'rollup': roll_query.buckets}


def route_for(source, pinned=None):
    """Freeze the read decision once so one response cannot mix generations.

    ``pinned`` makes a direct verifier read one named side for every area. The
    stored default lane applies to areas without an override.
    """
    route = settings(source)
    if pinned:
        route = dict(route, lane=pinned, areas={}, pinned=True)
    return route


def side_of(route, area):
    return lane_for(route, area)


def report_lanes(route):
    """The side each known area reads, plus the default for unseen areas."""
    return {name: side_of(route, name) for name in route['areas']} | {None: route['lane']}


def request(stores, window, at, minimum, pinned=None):
    minimum = 0 if minimum is None else minimum
    if at is not None and at < minimum:
        raise Reject(400, 'water_below_minimum')
    area = window[0]
    with stores.journal.connection() as source:
        route = route_for(source, pinned)
    with stores.journal.connection() as journal, stores.rollup.connection() as rollup:
        waves = {'journal': water(journal), 'rollup': roll_query.cursor(rollup)['water']}
    # A minimum always names a receipt watermark the caller needs to see.
    floor = minimum
    if area:
        # A single-area read only touches that area's side.
        needed = [side_of(route, area)]
        target = at if at is not None else max(floor, waves[needed[0]])
    else:
        # A cross-area report may reach areas on both sides. It is answered at
        # one shared receipt watermark so no area is spliced in from a
        # different point of the revision chain. A pinned verifier reads one
        # named side for every area, so only that side constrains it.
        needed = list(dict.fromkeys([route['lane']] if route.get('pinned')
                                    else [route['lane']] + [side_of(route, name) for name in route['areas']]))
        target = at if at is not None else max(floor, min(waves[lane] for lane in needed))
    short = [lane for lane in needed if waves[lane] < target]
    # Only a cross-area report may substitute the raw ledger. A single-area
    # read keeps its assigned side, and a pinned verifier keeps the side it was
    # told to read, so both report 425 instead of silently changing sources.
    fallback = not area and not pinned and bool(short) and waves['journal'] >= target \
        and any(lane != 'journal' for lane in short)
    if fallback:
        needed = ['journal']
    elif short:
        raise Reject(425, 'water_pending', water=min(waves.values()), required=target,
                     lane=route['lane'], epoch=route['epoch'], edition=route['edition'],
                     lanes=report_lanes(route), pending={lane: waves[lane] for lane in short},
                     waters=waves)
    sleep(route['query_delay_ms'] / 1000)
    rows = []
    for lane in needed:
        with stores.journal.connection() if lane == 'journal' else stores.rollup.connection() as db:
            side = SOURCES[lane](db, target, *window)
        if fallback:
            rows.extend(side)
        elif area or route.get('pinned'):
            rows.extend(side)
        else:
            rows.extend([row for row in side if side_of(route, row['area']) == lane])
    rows.sort(key=lambda row: (row['area'], row['minute']))
    used = {row['area']: ('journal' if fallback else side_of(route, row['area'])) for row in rows}
    if area and area not in used:
        used[area] = 'journal' if fallback else side_of(route, area)
    # Report the side each area actually used, including areas on the default
    # lane that have no stored override.
    lanes = {name: ('journal' if fallback else side) for name, side in report_lanes(route).items()}
    lanes.update(used)
    return dict(lane=route['lane'], epoch=route['epoch'], edition=route['edition'],
                query_delay_ms=route['query_delay_ms'], water=target,
                default_lane=route['lane'], area_lanes=used, lanes=lanes,
                fallback='journal' if fallback else None, buckets=rows)
