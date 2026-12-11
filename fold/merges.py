from psycopg.types.json import Jsonb

from fold.errors import Reject
from fold.operator_log import log
from fold.revisions import current
from fold.shared import checksum
from fold.validation import identifier, integer

MAX_REV = 2_000_000_000


def request_fields(body):
    """合并入口的请求正文：主号、副号、两边核对过的修订号、主号保留读数。"""
    keep = body.get('units')
    return dict(
        token=identifier(body.get('token')),
        primary=identifier(body.get('primary')),
        secondary=identifier(body.get('secondary')),
        primary_rev=integer(body.get('primary_rev'), 0, MAX_REV),
        secondary_rev=integer(body.get('secondary_rev'), 0, MAX_REV),
        area=identifier(body.get('area')),
        second=integer(body.get('second'), 0, 4_102_444_799),
        units=None if keep is None else integer(keep, -1_000_000, 1_000_000),
    )


def is_frozen(db, sample):
    """副号在合并水位之后是否已被并入别的主号。"""
    return db.execute('SELECT 1 FROM merges WHERE secondary_sample=%s LIMIT 1',
                      (sample,)).fetchone() is not None


def merge(db, body):
    fields = request_fields(body)
    if fields['primary'] == fields['secondary']:
        raise Reject(400, 'same_sample')
    # 与修订入口一致先取全局写锁，让并发合并/修订在同一行锁上串行化，
    # 重复请求随后走幂等分支而不是撞唯一约束
    clock = db.execute('SELECT water, digest FROM write_clock FOR UPDATE').fetchone()
    # 幂等：同令牌同正文返回原回执，正文不一致按令牌冲突处理
    prior = db.execute('SELECT seq, primary_rev AS rev, body FROM merges WHERE token=%s',
                       (fields['token'],)).fetchone()
    if prior:
        if prior['body'] != fields:
            raise Reject(409, 'token_reused', seq=prior['seq'])
        return dict(seq=prior['seq'], rev=prior['rev'], replay=True,
                    primary=prior['body']['primary'],
                    secondary=prior['body']['secondary'])
    primary = current(db, fields['primary'])
    secondary = current(db, fields['secondary'])
    if not primary or not secondary:
        raise Reject(409, 'unknown_sample',
                     primary=primary is not None, secondary=secondary is not None)
    # 已经被并入的号码只能继续当主号，不能再当副号或接修订
    if is_frozen(db, fields['primary']) or is_frozen(db, fields['secondary']):
        raise Reject(409, 'sample_frozen')
    if primary['rev'] != fields['primary_rev'] or secondary['rev'] != fields['secondary_rev']:
        raise Reject(409, 'stale_revision',
                     primary_current=primary['rev'], secondary_current=secondary['rev'])
    if fields['units'] is None and primary['units'] is None:
        raise Reject(409, 'nothing_to_withdraw', current=primary['rev'])
    seq = clock['water'] + 1
    record = dict(seq=seq, kind='merge', token=fields['token'],
                  primary=fields['primary'], secondary=fields['secondary'],
                  primary_rev=primary['rev'] + 1, secondary_rev=secondary['rev'],
                  area=fields['area'], second=fields['second'], units=fields['units'])
    digest = checksum(clock['digest'], record)
    db.execute('''INSERT INTO merges(seq, token, primary_sample, secondary_sample,
                      primary_rev, secondary_rev, area, second, units, body, previous, digest)
                  VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)''',
               (seq, fields['token'], fields['primary'], fields['secondary'],
                primary['rev'] + 1, secondary['rev'], fields['area'], fields['second'],
                fields['units'], Jsonb(fields),
                Jsonb(dict(primary=primary, secondary=secondary)), digest))
    db.execute('UPDATE write_clock SET water=%s, digest=%s', (seq, digest))
    log(db, 'merge', water=seq, primary=fields['primary'], secondary=fields['secondary'],
        primary_rev=primary['rev'] + 1, secondary_rev=secondary['rev'])
    return dict(seq=seq, rev=primary['rev'] + 1, replay=False,
                primary=fields['primary'], secondary=fields['secondary'])


def history(db, after, limit, sample=None):
    rows = db.execute('''SELECT seq, primary_rev AS rev, body, previous, digest FROM merges
                         WHERE seq>%s AND (%s::text IS NULL OR primary_sample=%s
                                           OR secondary_sample=%s)
                         ORDER BY seq LIMIT %s''',
                      (after, sample, sample, sample, limit)).fetchall()
    for row in rows:
        body = row['body']
        row['kind'] = 'merge'
        row['body'] = dict(kind='merge', token=body['token'],
                           primary=body['primary'],
                           secondary=body['secondary'],
                           primary_rev=row['rev'],
                           secondary_rev=body['secondary_rev'],
                           area=body['area'], second=body['second'], units=body['units'])
    return rows
