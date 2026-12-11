from datetime import timezone

from psycopg.types.json import Jsonb

from fold import raw_query, roll_query
from fold.errors import Reject
from fold.operator_log import log
from fold.proofs import identity
from fold.revisions import water
from fold.settings import settings
from fold.shared import ZERO_DIGEST, checksum

DEFAULT_BATCH = 128
MAX_BATCH = 200


def _receipts(source, replica, chosen):
    source_receipts = identity(source, chosen, False)
    rollup_receipts = identity(replica, chosen, True)
    if source_receipts is None:
        raise Reject(425, 'water_pending', water=water(source), required=chosen)
    if rollup_receipts is None:
        raise Reject(425, 'water_pending', water=roll_query.cursor(replica)['water'],
                     required=chosen, side='rollup')
    return source_receipts, rollup_receipts


def start(stores, at):
    with stores.journal.connection() as source, stores.rollup.connection() as replica:
        epoch = settings(source)['epoch']
        origin = water(source)
        if at > origin:
            raise Reject(425, 'water_pending', water=origin, required=at)
        existing = source.execute('''SELECT * FROM verification_runs
                                     WHERE status='running' ORDER BY id DESC LIMIT 1''').fetchone()
        if existing:
            if existing['water'] == at and existing['epoch'] == epoch:
                return existing, False
            raise Reject(409, 'verification_already_running', run=existing['id'],
                         water=existing['water'])
        candidate = roll_query.cursor(replica)['water']
        total = raw_query.bucket_count(source, at)
        row = source.execute('''INSERT INTO verification_runs(epoch, water, status, total_buckets)
                                VALUES (%s,%s,'running',%s) RETURNING *''', (epoch, at, total)).fetchone()
        log(source, 'verification', run=row['id'], water=at, status='running',
            total_buckets=total, rollup_water=candidate)
        return row, True


def _load_run(source, run_id):
    row = source.execute('SELECT * FROM verification_runs WHERE id=%s FOR UPDATE', (run_id,)).fetchone()
    if not row:
        raise Reject(404, 'verification_not_found')
    return row


def advance(stores, run_id, batch):
    with stores.journal.connection() as source, stores.rollup.connection() as replica:
        row = _load_run(source, run_id)
        if row['status'] != 'running':
            return row
        chosen = row['water']
        origin = water(source)
        candidate = roll_query.cursor(replica)['water']
        if chosen > origin:
            raise Reject(425, 'water_pending', water=origin, required=chosen)
        if chosen > candidate:
            raise Reject(425, 'water_pending', water=candidate, required=chosen, side='rollup')
        source_receipts, rollup_receipts = _receipts(source, replica, chosen)
        if row['checked_buckets'] == 0:
            if source_receipts != rollup_receipts:
                return _mark_different(source, row,
                                       dict(kind='receipts', source=source_receipts,
                                            rollup=rollup_receipts))
            source.execute('''UPDATE verification_runs SET source_receipts=%s, rollup_receipts=%s
                              WHERE id=%s''', (source_receipts, rollup_receipts, run_id))
        elif row['source_receipts'] != source_receipts or row['rollup_receipts'] != rollup_receipts:
            return _mark_different(source, row, dict(kind='receipts_moved'))
        left = raw_query.bucket_chunk(source, chosen, row['last_area'], row['last_minute'], batch)
        right = roll_query.bucket_chunk(replica, chosen, row['last_area'], row['last_minute'], batch)
        if left != right:
            return _mark_different(source, row, _first_mismatch(left, right))
        if not left:
            return _finish(source, replica, row, source_receipts, rollup_receipts, candidate)
        last = left[-1]
        checked = row['checked_buckets'] + len(left)
        updated = source.execute('''UPDATE verification_runs
                                    SET last_area=%s, last_minute=%s, checked_buckets=%s, updated_at=now()
                                    WHERE id=%s RETURNING *''',
                                 (last['area'], last['minute'], checked, run_id)).fetchone()
        log(source, 'verification', run=run_id, water=chosen, status='advancing',
            checked=checked, total=row['total_buckets'])
        return updated


def _finish(source, replica, row, source_receipts, rollup_receipts, candidate):
    if row['checked_buckets'] != row['total_buckets'] or row['checked_buckets'] == 0:
        return _mark_different(source, row,
                               dict(kind='coverage', checked=row['checked_buckets'],
                                    total=row['total_buckets']))
    chosen = row['water']
    # 覆盖全部桶后，在同一冻结水位上取完整快照并计算与一次完整核验相同的摘要
    full_left = raw_query.buckets(source, chosen)
    full_right = roll_query.buckets(replica, chosen)
    if full_left != full_right or len(full_left) != row['checked_buckets']:
        return _mark_different(source, row,
                               dict(kind='final_snapshot', left=len(full_left),
                                    right=len(full_right), checked=row['checked_buckets']))
    left_digest = checksum(ZERO_DIGEST, full_left)
    right_digest = checksum(ZERO_DIGEST, full_right)
    details = dict(source_water=water(source), rollup_water=candidate, status='match',
                   source_receipts=source_receipts, rollup_receipts=rollup_receipts,
                   source_buckets=left_digest, rollup_buckets=right_digest,
                   source_count=len(full_left), rollup_count=len(full_right),
                   verification_run=row['id'])
    cert = source.execute('''INSERT INTO certificates(epoch,water,passed,details)
                             VALUES (%s,%s,true,%s) RETURNING id, epoch, water, passed''',
                          (row['epoch'], chosen, Jsonb(details))).fetchone()
    finished = source.execute('''UPDATE verification_runs
                                 SET status='passed', certificate_id=%s,
                                     source_buckets=%s, rollup_buckets=%s, updated_at=now()
                                 WHERE id=%s RETURNING *''',
                              (cert['id'], left_digest, right_digest, row['id'])).fetchone()
    log(source, 'verification', run=row['id'], water=chosen, status='passed',
        certificate=cert['id'], buckets=row['checked_buckets'])
    return finished


def _mark_different(source, row, mismatch):
    updated = source.execute('''UPDATE verification_runs SET status='different', mismatch=%s, updated_at=now()
                                WHERE id=%s RETURNING *''', (Jsonb(mismatch), row['id'])).fetchone()
    log(source, 'verification', run=row['id'], water=row['water'], status='different', mismatch=mismatch)
    return updated


def _first_mismatch(left, right):
    for index in range(max(len(left), len(right))):
        a = left[index] if index < len(left) else None
        b = right[index] if index < len(right) else None
        if a != b:
            return dict(kind='bucket', index=index, journal=a, rollup=b)
    return dict(kind='bucket')


def latest(source, run_id=None):
    if run_id is not None:
        row = source.execute('SELECT * FROM verification_runs WHERE id=%s', (run_id,)).fetchone()
        if not row:
            raise Reject(404, 'verification_not_found')
        return row
    return source.execute('''SELECT * FROM verification_runs ORDER BY id DESC LIMIT 1''').fetchone()


def describe(row):
    if not row:
        return None
    data = dict(row)
    data['progress'] = dict(checked=row['checked_buckets'], total=row['total_buckets'],
                            last_area=row['last_area'], last_minute=row['last_minute'])
    data.pop('last_area', None)
    data.pop('last_minute', None)
    for key in ('made_at', 'updated_at'):
        if data.get(key) is not None:
            data[key] = data[key].astimezone(timezone.utc).isoformat(timespec='milliseconds')
    return data
