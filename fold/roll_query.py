def buckets(db, water, area=None, start=0, end=4_102_444_800):
    return db.execute('''SELECT area, minute, n, total FROM (
                           SELECT DISTINCT ON(area, minute) area, minute, n, total
                           FROM bucket_step WHERE seq<=%s AND minute >= %s AND minute < %s
                             AND (%s::text IS NULL OR area=%s)
                           ORDER BY area, minute, seq DESC
                         ) AS state WHERE n>0 ORDER BY area, minute''', (water, start, end, area, area)).fetchall()


def bucket_chunk(db, water, after_area, after_minute, limit):
    """滚算侧同水位续页：取每桶不晚于水位的最后一步，再按键集推进。"""
    return db.execute('''SELECT area, minute, n, total FROM (
                           SELECT DISTINCT ON(area, minute) area, minute, n, total
                           FROM bucket_step WHERE seq<=%s
                           ORDER BY area, minute, seq DESC
                         ) AS state
                         WHERE n>0 AND (%s::text IS NULL OR (area, minute) > (%s, %s))
                         ORDER BY area, minute LIMIT %s''',
                      (water, after_area, after_area, after_minute, limit)).fetchall()


def bucket_count(db, water):
    return db.execute('''SELECT count(*) AS n FROM (
                           SELECT DISTINCT ON(area, minute) area, minute
                           FROM bucket_step WHERE seq<=%s ORDER BY area, minute, seq DESC
                         ) AS state WHERE n>0''', (water,)).fetchone()['n']


def cursor(db):
    return db.execute('SELECT water, redis_id, duplicates FROM applied_cursor').fetchone()
