from psycopg.types.json import Jsonb

from fold.errors import Reject
from fold.shared import checksum


def current(db, sample):
    """样本在最新水位的状态，合并后的主号读 merges、被并副号停在合并前修订。"""
    revision = db.execute('''SELECT seq, sample, rev, area, second, units FROM revisions
                             WHERE sample=%s ORDER BY seq DESC LIMIT 1''', (sample,)).fetchone()
    merged = db.execute('''SELECT seq, primary_sample AS sample, primary_rev AS rev,
                                  area, second, units FROM merges
                           WHERE primary_sample=%s ORDER BY seq DESC LIMIT 1''', (sample,)).fetchone()
    if merged is not None and (revision is None or merged['seq'] > revision['seq']):
        return merged
    return revision


def water(db):
    return db.execute('SELECT water FROM write_clock').fetchone()['water']


def submit(db, body):
    clock = db.execute('SELECT water, digest FROM write_clock FOR UPDATE').fetchone()
    found = db.execute('SELECT seq, rev, body FROM revisions WHERE token=%s', (body['token'],)).fetchone()
    if found:
        if found['body'] != body:
            raise Reject(409, 'token_reused', seq=found['seq'])
        return dict(seq=found['seq'], rev=found['rev'], replay=True)
    # 副号自合并水位起停止接收新修订；原请求重发由上面的令牌分支取回原回执
    frozen = db.execute('SELECT seq FROM merges WHERE secondary_sample=%s LIMIT 1',
                        (body['sample'],)).fetchone()
    if frozen:
        raise Reject(409, 'sample_frozen', water=frozen['seq'])
    before = current(db, body['sample'])
    rev = before['rev'] if before else 0
    if body['expect'] != rev:
        raise Reject(409, 'stale_revision', current=rev)
    if body['units'] is None and (not before or before['units'] is None):
        raise Reject(409, 'nothing_to_withdraw', current=rev)
    seq = clock['water'] + 1
    digest = checksum(clock['digest'], dict(seq=seq, **body))
    db.execute('''INSERT INTO revisions(seq, token, sample, rev, area, second, units, body, previous, digest)
                  VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)''',
               (seq, body['token'], body['sample'], rev + 1, body['area'], body['second'],
                body['units'], Jsonb(body), Jsonb(before), digest))
    db.execute('UPDATE write_clock SET water=%s, digest=%s', (seq, digest))
    return dict(seq=seq, rev=rev + 1, replay=False)


def history(db, after, limit, sample=None):
    return db.execute('''SELECT seq, rev, body, previous, digest FROM revisions WHERE seq>%s
                         AND (%s::text IS NULL OR sample=%s) ORDER BY seq LIMIT %s''',
                      (after, sample, sample, limit)).fetchall()
