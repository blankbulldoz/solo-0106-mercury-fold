def buckets(db, water, area=None, start=0, end=4_102_444_800):
    return db.execute('''SELECT area, minute, n, total FROM (
                           SELECT DISTINCT ON(area, minute) area, minute, n, total
                           FROM bucket_step WHERE seq<=%s AND minute >= %s AND minute < %s
                             AND (%s::text IS NULL OR area=%s)
                           ORDER BY area, minute, seq DESC
                         ) AS state WHERE n>0 ORDER BY area, minute''', (water, start, end, area, area)).fetchall()


def samples(db, water, area, minute, after, limit):
    return db.execute('''SELECT sample, rev, units FROM (
                           SELECT DISTINCT ON(sample) sample, rev, units
                           FROM member_step
                           WHERE area=%s AND minute=%s AND seq<=%s
                           ORDER BY sample, seq DESC
                         ) AS state
                         WHERE units IS NOT NULL AND (%s::text IS NULL OR sample COLLATE "C" > %s)
                         ORDER BY sample COLLATE "C" LIMIT %s''',
                      (area, minute, water, after, after, limit)).fetchall()


def cursor(db):
    return db.execute('SELECT water, redis_id, duplicates FROM applied_cursor').fetchone()
