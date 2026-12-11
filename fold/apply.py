from fold.deltas import contributions, merge_contributions
from fold.shared import ZERO_DIGEST, checksum


def _chain_event(event):
    """生成与原始账 checksum 输入一致的规范化字段。"""
    return dict(seq=event['seq'], **event['body'])


def consume(db, redis_id, event):
    marker = db.execute('SELECT water FROM applied_cursor FOR UPDATE').fetchone()['water']
    seq, digest = event['seq'], event['digest']
    if seq <= marker:
        existing = db.execute('SELECT digest FROM application WHERE seq=%s', (seq,)).fetchone()
        if existing is None or existing['digest'] != digest:
            raise ValueError(f'conflicting revision: {seq}')
        db.execute('UPDATE applied_cursor SET redis_id=%s, duplicates=duplicates+1', (redis_id,))
        return
    if seq != marker + 1:
        raise ValueError(f'gap at {marker + 1}, got {seq}')
    prior = db.execute('SELECT digest FROM application WHERE seq=%s', (marker,)).fetchone()
    if checksum(prior['digest'] if prior else ZERO_DIGEST, _chain_event(event)) != digest:
        raise ValueError(f'unexpected digest: {seq}')
    db.execute('INSERT INTO application VALUES (%s,%s,%s)', (seq, event['body']['token'], digest))
    if event.get('kind') == 'merge':
        deltas = merge_contributions(event['previous'], event['body'])
    else:
        deltas = contributions(event['previous'], event['body'])
    for (area, minute), (count, units) in deltas.items():
        last = db.execute('''SELECT n, total FROM bucket_step WHERE area=%s AND minute=%s
                             ORDER BY seq DESC LIMIT 1''', (area, minute)).fetchone()
        n, total = (last['n'], last['total']) if last else (0, 0)
        db.execute('INSERT INTO bucket_step VALUES (%s,%s,%s,%s,%s)',
                   (area, minute, seq, n + count, total + units))
    db.execute('UPDATE applied_cursor SET water=%s, redis_id=%s', (seq, redis_id))
