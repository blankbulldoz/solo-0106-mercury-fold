import json

from fold.revisions import history
from fold.shared import STREAM, Stores, message_bus
from fold.workloop import forever


def publish(stores, bus):
    with stores.journal.connection() as db:
        marker = db.execute('SELECT water FROM emitted FOR UPDATE').fetchone()['water']
        rows = history(db, marker, 32)
        for row in rows:
            bus.xadd(STREAM, {'event': json.dumps(row, separators=(',', ':'))})
        if rows:
            db.execute('UPDATE emitted SET water=%s', (rows[-1]['seq'],))
    return bool(rows)


if __name__ == '__main__':
    stores, bus = Stores(size=2), message_bus()
    forever(lambda: publish(stores, bus))
