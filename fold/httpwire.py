import json
import select
import socket
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlsplit

import psycopg
from psycopg_pool import PoolTimeout

from fold.errors import ClientGone, Reject


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def content(self):
        if not self.headers.get('Content-Type', '').startswith('application/json'):
            raise Reject(415, 'json_required')
        try:
            length = int(self.headers.get('Content-Length', '0'))
        except ValueError:
            raise Reject(400, 'invalid_length') from None
        if not 1 <= length <= 8192:
            raise Reject(413, 'invalid_length')
        try:
            body = json.loads(self.rfile.read(length))
        except (ValueError, UnicodeError):
            raise Reject(400, 'invalid_json') from None
        if not isinstance(body, dict):
            raise Reject(400, 'object_required')
        return body

    def send(self, status, data, kind='application/json; charset=utf-8'):
        encoded = data if isinstance(data, bytes) else json.dumps(data, separators=(',', ':'), ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(encoded)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(encoded)

    def peer_gone(self):
        """Non-blocking check for early caller disconnect during a long wait.

        A readable socket with an empty peek means FIN; a reset raises. Data
        already pipelined by the client is left untouched (peek only).
        """
        try:
            readable, _, _ = select.select([self.connection], [], [], 0)
            if not readable:
                return False
            return self.connection.recv(1, socket.MSG_PEEK) == b''
        except OSError:
            return True

    def exchange(self):
        location = urlsplit(self.path)
        try:
            values = parse_qs(location.query, keep_blank_values=True, max_num_fields=16)
            if any(len(items) != 1 for items in values.values()):
                raise Reject(400, 'unique_parameters_required')
            params = {key: items[0] for key, items in values.items()}
            self.server.api.handle(self, location.path, params)
        except ClientGone:
            self.close_connection = True
        except Reject as exc:
            if self.command == 'POST':
                self.close_connection = True
            self.send(exc.status, exc.body)
        except (psycopg.Error, PoolTimeout) as exc:
            self.log_error('Database request failed: %s', exc)
            self.send(503, {'code': 'storage_unavailable'})
        except ValueError:
            self.send(400, {'code': 'invalid_parameters'})

    def run_exchange(self):
        self.connection.settimeout(8)
        try:
            self.exchange()
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True

    do_GET = run_exchange
    do_POST = run_exchange
