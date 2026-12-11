def buckets(db, water, area=None, start=0, end=4_102_444_800):
    return db.execute('''WITH state AS (
                           SELECT DISTINCT ON(area, minute) area, minute, n, total, samples
                           FROM bucket_step WHERE seq<=%s AND minute >= %s AND minute < %s
                             AND (%s::text IS NULL OR area=%s)
                           ORDER BY area, minute, seq DESC
                         )
                         SELECT area, minute, n, total,
                                samples[((n+1)/2)::int] AS median,
                                samples[((19*n+19)/20)::int] AS p95
                         FROM state WHERE n>0 ORDER BY area, minute''', (water, start, end, area, area)).fetchall()


def cursor(db):
    return db.execute('SELECT water, redis_id, duplicates FROM applied_cursor').fetchone()
