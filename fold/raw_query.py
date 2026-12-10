def buckets(db, water, area=None, start=0, end=4_102_444_800):
    return db.execute('''WITH state AS (
                           SELECT DISTINCT ON(sample) sample, area, second, units
                           FROM revisions WHERE seq<=%s ORDER BY sample, seq DESC
                         )
                         SELECT area, (second/60)*60 AS minute, count(*) AS n, sum(units) AS total
                         FROM state WHERE units IS NOT NULL AND second >= %s AND second < %s
                           AND (%s::text IS NULL OR area=%s)
                         GROUP BY area, minute ORDER BY area, minute''', (water, start, end, area, area)).fetchall()
