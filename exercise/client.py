import json
import os
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = os.getenv('MF_API', 'http://api:8080')
START = 1_767_225_600


def call(path, body=None, code=200, **params):
    if params:
        path += '?' + urlencode(params)
    request = Request(ROOT + path, data=None if body is None else json.dumps(body).encode(),
                      headers={'Content-Type': 'application/json'})
    try:
        response = urlopen(request, timeout=5)
    except HTTPError as exc:
        response = exc
    with response:
        packet = json.load(response)
        if response.code != code:
            raise RuntimeError(f'{path} expected {code}, got {response.code}: {packet}')
        return packet


def until(read, ready, timeout=8):
    deadline = monotonic() + timeout
    while True:
        item = read()
        if ready(item):
            return item
        if monotonic() >= deadline:
            raise RuntimeError(f'condition timed out: {item}')
        sleep(0.035)


def panel():
    return call('/v1/panel')


def edit(**changes):
    return call('/v1/reload', {'edition': panel()['route']['edition'], **changes})


def catchup(water):
    return until(panel, lambda state: state['rollup_water'] >= water)


def inspect(lane, area=None, **point):
    return call('/v1/inspect', start=START, end=START + 60 * 60 * 4, lane=lane,
                **({'area': area} if area else {}), **point)
