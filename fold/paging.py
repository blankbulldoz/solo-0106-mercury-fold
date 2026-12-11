import base64
import json
import re

from fold.errors import Reject
from fold.validation import MAX_SEC

IDENT = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,71}\Z')


def encode_page(water, area, minute, after):
    payload = json.dumps(dict(v=1, water=water, area=area, minute=minute, after=after),
                         separators=(',', ':'), ensure_ascii=True)
    return base64.urlsafe_b64encode(payload.encode()).decode().rstrip('=')


def decode_page(token):
    try:
        data = json.loads(base64.urlsafe_b64decode(token + '=' * (-len(token) % 4)))
    except (ValueError, TypeError):
        raise Reject(400, 'invalid_page') from None
    if not isinstance(data, dict) or data.get('v') != 1:
        raise Reject(400, 'invalid_page')
    water, area, minute, after = data.get('water'), data.get('area'), data.get('minute'), data.get('after')
    valid = (type(water) is int and 0 <= water <= 10**18
             and isinstance(area, str) and IDENT.fullmatch(area)
             and type(minute) is int and 0 <= minute <= MAX_SEC - 60 and minute % 60 == 0
             and (after is None or (isinstance(after, str) and IDENT.fullmatch(after))))
    if not valid:
        raise Reject(400, 'invalid_page')
    return dict(water=water, area=area, minute=minute, after=after)
