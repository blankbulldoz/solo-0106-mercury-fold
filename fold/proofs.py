from psycopg.types.json import Jsonb

from fold import raw_query, roll_query
from fold.errors import Reject
from fold.operator_log import log
from fold.revisions import water
from fold.settings import settings
from fold.shared import ZERO_DIGEST, checksum


def identity(db, seq, mirror):
    if not seq:
        return ZERO_DIGEST
    if mirror:
        row = db.execute('SELECT digest FROM application WHERE seq=%s', (seq,)).fetchone()
    else:
        row = db.execute('SELECT digest FROM revisions WHERE seq=%s', (seq,)).fetchone()
        if row is None:
            row = db.execute('SELECT digest FROM merges WHERE seq=%s', (seq,)).fetchone()
    return row['digest'] if row else None


def compare(stores, at=None):
    with stores.journal.connection() as source, stores.rollup.connection() as replica:
        origin = water(source)
        candidate = roll_query.cursor(replica)['water']
        epoch = settings(source)['epoch']
        chosen = origin if at is None else at
        if chosen > origin:
            raise Reject(425, 'water_pending', water=origin, required=chosen)
        same = False
        details = dict(source_water=origin, rollup_water=candidate)
        if chosen <= candidate:
            a = raw_query.buckets(source, chosen)
            b = roll_query.buckets(replica, chosen)
            a_digest, b_digest = identity(source, chosen, False), identity(replica, chosen, True)
            left = checksum(ZERO_DIGEST, a)
            right = checksum(ZERO_DIGEST, b)
            same = a_digest is not None and a_digest == b_digest and a == b
            details.update(source_receipts=a_digest, rollup_receipts=b_digest,
                           source_buckets=left, rollup_buckets=right,
                           source_count=len(a), rollup_count=len(b),
                           status='match' if same else 'different')
        else:
            details['status'] = 'pending'
        row = source.execute('''INSERT INTO certificates(epoch,water,passed,details) VALUES (%s,%s,%s,%s)
                                RETURNING id, epoch, water, passed''',
                             (epoch, chosen, same, Jsonb(details))).fetchone()
        log(source, 'proof', certificate=row['id'], water=chosen, status=details['status'])
    return dict(row, **details)


def recent(db):
    row = db.execute('SELECT id, epoch, water, passed, details FROM certificates ORDER BY id DESC LIMIT 1').fetchone()
    return row
