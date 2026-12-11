def buckets(db, water, area=None, start=0, end=4_102_444_800):
    return db.execute('''WITH state AS (
                           SELECT DISTINCT ON(sample) sample, area, second, units
                           FROM revisions WHERE seq<=%s ORDER BY sample, seq DESC
                         ), pinned AS (
                           SELECT area, (second/60)*60 AS minute, units
                           FROM state WHERE units IS NOT NULL AND second >= %s AND second < %s
                             AND (%s::text IS NULL OR area=%s)
                         ), ranked AS (
                           SELECT area, minute, count(*) AS n, sum(units) AS total,
                                  array_agg(units ORDER BY units) AS samples
                           FROM pinned GROUP BY area, minute
                         )
                         SELECT area, minute, n, total,
                                samples[((n+1)/2)::int] AS median,
                                samples[((19*n+19)/20)::int] AS p95
                         FROM ranked ORDER BY area, minute''', (water, start, end, area, area)).fetchall()
