from time import sleep

from fold import raw_query, roll_query
from fold.errors import Reject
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
