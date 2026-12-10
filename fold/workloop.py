import logging
import time

import psycopg
import redis
from psycopg_pool import PoolTimeout


def forever(step):
    logging.basicConfig(format='%(asctime)s %(message)s')
    logging.getLogger().setLevel(logging.INFO)
    while True:
        try:
            if not step():
                time.sleep(0.03)
        except (psycopg.Error, redis.RedisError, PoolTimeout, ValueError):
            logging.exception('Delivery stopped at last durable checkpoint')
            time.sleep(0.5)
