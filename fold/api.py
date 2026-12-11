from fold.assets import STATIC, asset
from fold.errors import Reject
from fold.handoff import switch
from fold.proofs import compare
from fold.read_service import request
from fold.reclaim import execute_token, get_result, overview, preview as reclaim_preview, run_now
from fold.revisions import history, submit
from fold.settings import reload
from fold.status import panel
from fold.shared import message_bus
from fold.validation import identifier, integer, line, revision, window


class API:
    def __init__(self, stores, bus=None):
        self.stores = stores
        self.bus = bus or message_bus()

    def handle(self, http, path, params):
        if http.command == 'GET' and path in STATIC:
            http.send(200, *asset(path))
        elif http.command == 'GET':
            http.send(200, self.get(path, params))
        elif path in {'/v1/revisions', '/v1/proofs', '/v1/route', '/v1/reload',
                      '/v1/reclaim', '/v1/reclaim/preview'}:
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
        if path == '/v1/reclaim':
            return overview(self.stores, self.bus)
        if path == '/v1/reclaim/preview':
            return reclaim_preview(self.stores, self.bus, issue=True)
        if path.startswith('/v1/reclaim/result/'):
            token = path[len('/v1/reclaim/result/'):]
            return get_result(self.stores, token)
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
        raise Reject(404, 'unknown_endpoint')

    def post(self, path, body):
        if path == '/v1/proofs':
            return 201, compare(self.stores, line(body, 'at'))
        if path == '/v1/route':
            return 200, switch(self.stores, body)
        if path == '/v1/reclaim/preview':
            return 200, reclaim_preview(self.stores, self.bus, issue=True)
        if path == '/v1/reclaim':
            if body.get('action') == 'preview':
                return 200, reclaim_preview(self.stores, self.bus, issue=True)
            token = body.get('confirm_token') or body.get('plan') or body.get('token')
            if token:
                return 200, execute_token(self.stores, self.bus, token)
            return 200, run_now(self.stores, self.bus)
        with self.stores.journal.connection() as source:
            if path == '/v1/reload':
                return 200, reload(source, body)
            receipt = submit(source, revision(body))
            return (200 if receipt['replay'] else 201), receipt
