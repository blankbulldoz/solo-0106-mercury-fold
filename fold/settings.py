from fold.errors import Reject
from fold.operator_log import log
from fold.validation import integer


def settings(db, lock=False):
    sql = 'SELECT lane, epoch, edition, query_delay_ms, hold, max_lag FROM settings'
    return db.execute(sql + (' FOR UPDATE' if lock else '')).fetchone()


def reload(db, body):
    old = settings(db, lock=True)
    if integer(body.get('edition'), 1, 10**9) != old['edition']:
        raise Reject(409, 'edition_changed', edition=old['edition'])
    delay = integer(body.get('query_delay_ms', old['query_delay_ms']), 0, 500)
    lag = integer(body.get('max_lag', old['max_lag']), 0, 32)
    hold = body.get('hold', old['hold'])
    if type(hold) is not bool:
        raise Reject(400, 'invalid_hold')
    db.execute('UPDATE settings SET edition=edition+1, query_delay_ms=%s, hold=%s, max_lag=%s', (delay, hold, lag))
    new = settings(db)
    log(db, 'reload', old=old, new=new)
    return new
