def buckets(db, water, area=None, start=0, end=4_102_444_800):
    return db.execute('''WITH state AS (
                           SELECT DISTINCT ON(sample) sample, area, second, units
                           FROM revisions WHERE seq<=%s ORDER BY sample, seq DESC
                         )
                         SELECT area, (second/60)*60 AS minute, count(*) AS n, sum(units) AS total
                         FROM state WHERE units IS NOT NULL AND second >= %s AND second < %s
                           AND (%s::text IS NULL OR area=%s)
                         GROUP BY area, minute ORDER BY area, minute''', (water, start, end, area, area)).fetchall()


def samples(db, water, area, minute, after, limit):
    return db.execute('''WITH state AS (
                           SELECT DISTINCT ON(sample) sample, rev, area, second, units
                           FROM revisions WHERE seq<=%s ORDER BY sample, seq DESC
                         )
                         SELECT sample, rev, units FROM state
                         WHERE units IS NOT NULL AND area=%s AND second >= %s AND second < %s
                           AND (%s::text IS NULL OR sample COLLATE "C" > %s)
                         ORDER BY sample COLLATE "C" LIMIT %s''',
                      (water, area, minute, minute + 60, after, after, limit)).fetchall()
