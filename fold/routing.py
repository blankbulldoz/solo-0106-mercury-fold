LANES = ('journal', 'rollup')


def ensure(db):
    """Create the per-area policy table on volumes initialized before it existed."""
    db.execute('''CREATE TABLE IF NOT EXISTS area_routes (
      area text PRIMARY KEY,
      lane text NOT NULL CHECK (lane IN ('journal','rollup'))
    )''')


def lane_for(route, area):
    return route['areas'].get(area, route['lane'])
