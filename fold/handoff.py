from fold.errors import Reject
from fold.operator_log import log
from fold.proofs import identity
from fold.roll_query import cursor
from fold.routing import LANES, lane_for
from fold.settings import settings
from fold.validation import identifier, integer


def _target(body, current):
    """Resolve a route action into (area, lane).

    Without ``area`` the action moves the default lane and leaves every area
    override alone. With ``area`` only that area changes, so a pilot area can
    leave or rejoin the default flow without moving anyone else. ``lane`` may
    be omitted to flip the selected target.
    """
    area = body.get('area')
    lane = body.get('lane')
    if lane is not None and lane not in LANES:
        raise Reject(400, 'invalid_lane')
    if area is None:
        if lane is None:
            raise Reject(400, 'lane_required')
        if current['lane'] == lane:
            raise Reject(409, 'route_unchanged', lane=lane)
        return None, lane
    area = identifier(area)
    current_lane = lane_for(current, area)
    lane = lane or ('rollup' if current_lane == 'journal' else 'journal')
    if current_lane == lane:
        raise Reject(409, 'route_unchanged', area=area, lane=lane)
    return area, lane


def switch(stores, body):
    epoch = integer(body.get('epoch'), 1, 10**9)
    cert_id = integer(body.get('certificate'), 1, 10**18)
    with stores.journal.connection() as source, stores.rollup.connection() as rollup:
        current = settings(source, lock=True)
        if current['epoch'] != epoch:
            raise Reject(409, 'route_changed', **current)
        area, target = _target(body, current)
        cert = source.execute('SELECT * FROM certificates WHERE id=%s', (cert_id,)).fetchone()
        if not cert or cert['epoch'] != epoch or not cert['passed']:
            raise Reject(409, 'certificate_required')
        applied = cursor(rollup)['water']
        latest = source.execute('SELECT water FROM write_clock FOR UPDATE').fetchone()['water']
        # Moving a default lane or an area onto the replica needs a fresh,
        # applied candidate. Turning any area off the replica does not: the raw
        # ledger stays authoritative while the replica trails, so a recall only
        # needs a current-generation passing certificate.
        if target == 'rollup':
            if applied < cert['water'] or latest - cert['water'] > current['max_lag']:
                raise Reject(409, 'certificate_too_old', water=latest, certified=cert['water'], applied=applied)
            if identity(rollup, cert['water'], True) != cert['details']['rollup_receipts']:
                raise Reject(409, 'candidate_changed')
        if area is None:
            source.execute('UPDATE settings SET lane=%s, epoch=epoch+1', (target,))
        else:
            source.execute('''INSERT INTO area_routes(area, lane) VALUES (%s,%s)
                              ON CONFLICT (area) DO UPDATE SET lane=EXCLUDED.lane''', (area, target))
            source.execute('UPDATE settings SET epoch=epoch+1')
        log(source, 'switch', prior=current['lane'], target=target, area=area,
            epoch=epoch + 1, water=latest, certificate=cert_id)
        return settings(source)
