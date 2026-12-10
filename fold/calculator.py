import json

from fold.apply import consume
from fold.roll_query import cursor
from fold.settings import settings
from fold.shared import STREAM, Stores, message_bus
from fold.workloop import forever


def calculate(stores, bus):
    with stores.journal.connection() as source:
        if settings(source)['hold']:
            return False
    with stores.rollup.connection() as db:
        mark = cursor(db)['redis_id']
    deliveries = bus.xread({STREAM: mark}, count=32, block=120)
    for _, messages in deliveries:
        for redis_id, fields in messages:
            with stores.rollup.connection() as db:
                consume(db, redis_id, json.loads(fields['event']))
    return bool(deliveries)


if __name__ == '__main__':
    stores, bus = Stores(size=2), message_bus()
    forever(lambda: calculate(stores, bus))
