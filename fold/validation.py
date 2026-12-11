import re

from fold.errors import Reject

IDENT = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,71}\Z')
MAX_SEC = 4_102_444_800


def identifier(value):
    if not isinstance(value, str) or not IDENT.fullmatch(value):
        raise Reject(400, 'invalid_identifier')
    return value


def integer(value, low, high):
    if isinstance(value, str) and re.fullmatch(r'-?[0-9]{1,18}', value):
        value = int(value)
    if type(value) is not int or not low <= value <= high:
        raise Reject(400, 'invalid_integer', low=low, high=high)
    return value


def revision(body):
    units = body.get('units')
    if 'units' not in body:
        raise Reject(400, 'units_required')
    return dict(sample=identifier(body.get('sample')), token=identifier(body.get('token')),
                expect=integer(body.get('expect'), 0, 2_000_000_000),
                area=identifier(body.get('area')), second=integer(body.get('second'), 0, MAX_SEC - 1),
                units=None if units is None else integer(units, -1_000_000, 1_000_000))


def window(params):
    start = integer(params.get('start'), 0, MAX_SEC - 60)
    end = integer(params.get('end'), start + 60, min(MAX_SEC, start + 86400))
    if start % 60 or end % 60:
        raise Reject(400, 'minute_edges_required')
    return params.get('area') and identifier(params['area']), start, end


def line(params, key, default=None):
    return integer(params[key], 0, 10**18) if key in params else default


# Long-poll budget for a water-level wait. The drill budgets 250 ms; the cap
# stays well below the handler socket timeout so a caller can never pin a
# worker thread for longer than the transport itself tolerates.
WAIT_MAX_MS = 10_000


def wait_parameter(params):
    """Declared wait budget in milliseconds.

    ``wait_ms`` is the canonical wire name; ``wait`` and ``timeout_ms`` are
    accepted as aliases so clients written against either convention work.
    Absent or zero means the historical immediate-check behaviour.
    """
    for key in ('wait_ms', 'wait', 'timeout_ms', 'wait_for_ms', 'wait_time_ms'):
        if key in params:
            return integer(params[key], 0, WAIT_MAX_MS)
    return 0
