from http.server import ThreadingHTTPServer

from fold.api import API
from fold.httpwire import Handler
from fold.reclaim import ensure_schema
from fold.shared import Stores, message_bus


def main():
    stores = Stores()
    bus = message_bus()
    with stores.journal.connection() as db:
        ensure_schema(db)
    with ThreadingHTTPServer(('0.0.0.0', 8080), Handler) as server:
        server.api = API(stores, bus)
        server.serve_forever()


if __name__ == '__main__':
    main()
