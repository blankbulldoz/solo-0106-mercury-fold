from fold.deltas import contributions, membership
from fold.shared import ZERO_DIGEST, checksum


def consume(db, redis_id, event):
    marker = db.execute('SELECT water FROM applied_cursor FOR UPDATE').fetchone()['water']
    seq, body, digest = event['seq'], event['body'], event['digest']
    if seq <= marker:
        existing = db.execute('SELECT digest FROM application WHERE seq=%s', (seq,)).fetchone()
        if existing is None or existing['digest'] != digest:
            raise ValueError(f'conflicting revision: {seq}')
        db.execute('UPDATE applied_cursor SET redis_id=%s, duplicates=duplicates+1', (redis_id,))
        return
    if seq != marker + 1:
        raise ValueError(f'gap at {marker + 1}, got {seq}')
    prior = db.execute('SELECT digest FROM application WHERE seq=%s', (marker,)).fetchone()
    if checksum(prior['digest'] if prior else ZERO_DIGEST, dict(seq=seq, **body)) != digest:
        raise ValueError(f'unexpected digest: {seq}')
    db.execute('INSERT INTO application VALUES (%s,%s,%s)', (seq, body['token'], digest))
    for (area, minute), (count, units) in contributions(event['previous'], body).items():
        last = db.execute('''SELECT n, total FROM bucket_step WHERE area=%s AND minute=%s
                             ORDER BY seq DESC LIMIT 1''', (area, minute)).fetchone()
        n, total = (last['n'], last['total']) if last else (0, 0)
        db.execute('INSERT INTO bucket_step VALUES (%s,%s,%s,%s,%s)',
                   (area, minute, seq, n + count, total + units))
    for (area, minute), units in membership(event['previous'], body).items():
        db.execute('INSERT INTO member_step VALUES (%s,%s,%s,%s,%s,%s)',
                   (area, minute, body['sample'], seq, event['rev'], units))
    db.execute('UPDATE applied_cursor SET water=%s, redis_id=%s', (seq, redis_id))
