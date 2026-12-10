from datetime import timezone

from psycopg.types.json import Jsonb


def log(db, kind, **details):
    db.execute('INSERT INTO operators(kind, details) VALUES (%s,%s)', (kind, Jsonb(details)))


def timeline(db):
    rows = db.execute('''SELECT id, kind, details, made_at FROM operators
                         ORDER BY id DESC LIMIT 16''').fetchall()
    for row in rows:
        row['made_at'] = row['made_at'].astimezone(timezone.utc).isoformat(timespec='milliseconds')
    return rows
