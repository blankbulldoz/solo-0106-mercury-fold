from fold.deltas import membership
from fold.shared import Stores

DDL = '''CREATE TABLE IF NOT EXISTS member_step (
  area text NOT NULL, minute bigint NOT NULL, sample text NOT NULL,
  seq bigint NOT NULL REFERENCES application(seq),
  rev integer NOT NULL, units integer,
  PRIMARY KEY(area, minute, sample, seq)
)'''


def migrate(stores):
    with stores.rollup.connection() as db:
        db.execute(DDL)
        mark = db.execute('SELECT water FROM applied_cursor').fetchone()['water']
        done = db.execute('SELECT COALESCE(MAX(seq), 0) AS seq FROM member_step').fetchone()['seq']
    with stores.journal.connection() as db:
        rows = db.execute('''SELECT seq, rev, body, previous FROM revisions
                             WHERE seq>%s AND seq<=%s ORDER BY seq''', (done, mark)).fetchall()
    filled = 0
    with stores.rollup.connection() as db:
        for row in rows:
            for (area, minute), units in membership(row['previous'], row['body']).items():
                db.execute('''INSERT INTO member_step VALUES (%s,%s,%s,%s,%s,%s)
                              ON CONFLICT DO NOTHING''',
                           (area, minute, row['body']['sample'], row['seq'], row['rev'], units))
                filled += 1
    return dict(applied_water=mark, revisions_backfilled=len(rows), member_rows=filled)


if __name__ == '__main__':
    print(migrate(Stores(size=2)))
