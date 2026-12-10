from http.server import ThreadingHTTPServer

from fold.api import API
from fold.httpwire import Handler
from fold.shared import Stores


def main():
    stores = Stores()
    with ThreadingHTTPServer(('0.0.0.0', 8080), Handler) as server:
        server.api = API(stores)
        server.serve_forever()


if __name__ == '__main__':
    main()
