from time import sleep

from fold import raw_query, roll_query
from fold.errors import Reject
from fold.paging import decode_page, encode_page
from fold.revisions import water
from fold.settings import settings


def request(stores, window, at, minimum, pinned=None):
    if at is not None and at < minimum:
        raise Reject(400, 'water_below_minimum')
    with stores.journal.connection() as source:
        route = settings(source)
        if pinned:
            route = dict(route, lane=pinned)
        if route['lane'] == 'journal':
            available = water(source)
        else:
            with stores.rollup.connection() as replica:
                available = roll_query.cursor(replica)['water']
    required = at if at is not None else minimum
    if required > available:
        raise Reject(425, 'water_pending', water=available, required=required,
                     lane=route['lane'], epoch=route['epoch'])
    selected = available if at is None else at
    sleep(route['query_delay_ms'] / 1000)
    if route['lane'] == 'journal':
        with stores.journal.connection() as db:
            rows = raw_query.buckets(db, selected, *window)
    else:
        with stores.rollup.connection() as db:
            rows = roll_query.buckets(db, selected, *window)
    return dict(lane=route['lane'], epoch=route['epoch'], edition=route['edition'],
                query_delay_ms=route['query_delay_ms'], water=selected, buckets=rows)


def samples(stores, area, minute, at, limit, page):
    if page is not None:
        mark = decode_page(page)
        if ((area is not None and area != mark['area'])
                or (minute is not None and minute != mark['minute'])
                or (at is not None and at != mark['water'])):
            raise Reject(400, 'page_mismatch')
        area, minute, fixed, after = mark['area'], mark['minute'], mark['water'], mark['after']
    else:
        if area is None or minute is None:
            raise Reject(400, 'bucket_required')
        fixed, after = at, None
    with stores.journal.connection() as source:
        route = settings(source)
        if route['lane'] == 'journal':
            available = water(source)
        else:
            with stores.rollup.connection() as replica:
                available = roll_query.cursor(replica)['water']
    selected = available if fixed is None else fixed
    if selected > available:
        raise Reject(425, 'water_pending', water=available, required=selected,
                     lane=route['lane'], epoch=route['epoch'], page=page)
    sleep(route['query_delay_ms'] / 1000)
    if route['lane'] == 'journal':
        with stores.journal.connection() as db:
            rows = raw_query.samples(db, selected, area, minute, after, limit + 1)
    else:
        with stores.rollup.connection() as db:
            rows = roll_query.samples(db, selected, area, minute, after, limit + 1)
    following = None
    if len(rows) > limit:
        following = encode_page(selected, area, minute, rows[limit - 1]['sample'])
        rows = rows[:limit]
    return dict(lane=route['lane'], epoch=route['epoch'], edition=route['edition'],
                water=selected, area=area, minute=minute, rows=rows, next=following)
