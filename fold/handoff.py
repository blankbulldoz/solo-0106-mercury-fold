from fold.errors import Reject
from fold.operator_log import log
from fold.proofs import identity
from fold.roll_query import cursor
from fold.settings import settings
from fold.validation import integer


def switch(stores, body):
    epoch = integer(body.get('epoch'), 1, 10**9)
    cert_id = integer(body.get('certificate'), 1, 10**18)
    target = body.get('lane')
    if target not in ('journal', 'rollup'):
        raise Reject(400, 'invalid_lane')
    with stores.journal.connection() as source, stores.rollup.connection() as rollup:
        current = settings(source, lock=True)
        if current['epoch'] != epoch or current['lane'] == target:
            raise Reject(409, 'route_changed', **current)
        cert = source.execute('SELECT * FROM certificates WHERE id=%s', (cert_id,)).fetchone()
        if not cert or cert['epoch'] != epoch or not cert['passed']:
            raise Reject(409, 'certificate_required')
        applied = cursor(rollup)['water']
        latest = source.execute('SELECT water FROM write_clock FOR UPDATE').fetchone()['water']
        if applied < cert['water'] or latest - cert['water'] > current['max_lag']:
            raise Reject(409, 'certificate_too_old', water=latest, certified=cert['water'], applied=applied)
        if identity(rollup, cert['water'], True) != cert['details']['rollup_receipts']:
            raise Reject(409, 'candidate_changed')
        source.execute('UPDATE settings SET lane=%s, epoch=epoch+1', (target,))
        log(source, 'switch', prior=current['lane'], target=target,
            epoch=epoch + 1, water=latest, certificate=cert_id)
        return settings(source)
