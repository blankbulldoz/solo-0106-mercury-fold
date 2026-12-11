from fold.assets import STATIC, asset
from fold.errors import Reject
from fold.handoff import switch
from fold.merges import history as merge_history
from fold.merges import merge
from fold.proofs import compare
from fold.read_service import request
from fold.revisions import history, submit
from fold.settings import reload
from fold.status import panel
from fold.validation import identifier, integer, line, revision, window


class API:
    def __init__(self, stores):
        self.stores = stores

    def handle(self, http, path, params):
        if http.command == 'GET' and path in STATIC:
            http.send(200, *asset(path))
        elif http.command == 'GET':
            http.send(200, self.get(path, params))
        elif path in {'/v1/revisions', '/v1/proofs', '/v1/route', '/v1/reload', '/v1/merges'}:
            status, output = self.post(path, http.content())
            http.send(status, output)
        else:
            raise Reject(404, 'unknown_endpoint')

    def get(self, path, params):
        if path == '/health':
            with self.stores.journal.connection() as db:
                db.execute('SELECT 1')
            return dict(ready=True)
        if path == '/v1/panel':
            return panel(self.stores)
        if path in ('/v1/buckets', '/v1/inspect'):
            lane = params.get('lane') if path == '/v1/inspect' else None
            if path == '/v1/inspect' and lane not in ('journal', 'rollup'):
                raise Reject(400, 'invalid_lane')
            return request(self.stores, window(params), line(params, 'at'), line(params, 'minimum', 0), lane)
        if path == '/v1/revisions':
            limit = integer(params.get('limit', 50), 1, 200)
            sample = identifier(params['sample']) if 'sample' in params else None
            with self.stores.journal.connection() as source:
                return dict(rows=history(source, line(params, 'after', 0), limit, sample))
        if path == '/v1/merges':
            limit = integer(params.get('limit', 50), 1, 200)
            sample = identifier(params['sample']) if 'sample' in params else None
            with self.stores.journal.connection() as source:
                return dict(rows=merge_history(source, line(params, 'after', 0), limit, sample))
        raise Reject(404, 'unknown_endpoint')

    def post(self, path, body):
        if path == '/v1/proofs':
            return 201, compare(self.stores, line(body, 'at'))
        if path == '/v1/route':
            return 200, switch(self.stores, body)
        with self.stores.journal.connection() as source:
            if path == '/v1/reload':
                return 200, reload(source, body)
            if path == '/v1/merges':
                receipt = merge(source, body)
                return (200 if receipt['replay'] else 201), receipt
            receipt = submit(source, revision(body))
            return (200 if receipt['replay'] else 201), receipt
