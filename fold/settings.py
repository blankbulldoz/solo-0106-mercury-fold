import threading

from fold.errors import Reject
from fold.operator_log import log
from fold.routing import ensure
from fold.validation import integer

_lock = threading.Lock()
_ready = False


def prepare(db):
    """Create the per-area policy table once per process so a volume made
    before it existed keeps working."""
    global _ready
    if _ready:
        return
    with _lock:
        if not _ready:
            ensure(db)
            _ready = True


def snapshot(db):
    """Read the route and every area assignment from one statement.

    A read must not see a settings reload and an area switch as two different
    generations, so the whole decision comes from this single row.
    """
    prepare(db)
    row = db.execute('''SELECT lane, epoch, edition, query_delay_ms, hold, max_lag,
                               COALESCE((SELECT jsonb_object_agg(area, lane) FROM area_routes),
                                        '{}'::jsonb) AS areas
                        FROM settings''').fetchone()
    return dict(row)


def locked(db):
    prepare(db)
    db.execute('SELECT 1 FROM settings FOR UPDATE').fetchone()
    return snapshot(db)


def settings(db, lock=False):
    return locked(db) if lock else snapshot(db)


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
