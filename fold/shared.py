import hashlib
import json
import os

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from redis import Redis

STREAM = 'mercury:revisions:v1'
ZERO_DIGEST = '0' * 64


def checksum(prior, fields):
    payload = json.dumps(fields, sort_keys=True, separators=(',', ':'), ensure_ascii=True)
    return hashlib.sha256((prior + payload).encode()).hexdigest()


class Stores:
    def __init__(self, size=12):
        options = dict(min_size=1, max_size=size, timeout=2, open=True,
                       kwargs={'row_factory': dict_row, 'connect_timeout': 2,
                               'options': '-c statement_timeout=5000'})
        self.journal = ConnectionPool(os.environ['MF_JOURNAL'], **options)
        self.rollup = ConnectionPool(os.environ['MF_ROLLUP'], **options)


def message_bus():
    return Redis.from_url(os.environ['MF_REDIS'], decode_responses=True,
                          socket_timeout=2, socket_connect_timeout=2)
