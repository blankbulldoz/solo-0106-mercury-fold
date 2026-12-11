def buckets(db, water, area=None, start=0, end=4_102_444_800):
    return db.execute('''WITH state AS (
                           SELECT DISTINCT ON(sample) sample, area, second, units
                           FROM revisions WHERE seq<=%s ORDER BY sample, seq DESC
                         )
                         SELECT area, (second/60)*60 AS minute, count(*) AS n, sum(units) AS total
                         FROM state WHERE units IS NOT NULL AND second >= %s AND second < %s
                           AND (%s::text IS NULL OR area=%s)
                         GROUP BY area, minute ORDER BY area, minute''', (water, start, end, area, area)).fetchall()


def bucket_chunk(db, water, after_area, after_minute, limit):
    """同冻结水位的下一段桶，按键集 (area, minute) 稳定续页，不随新写入漂移。"""
    return db.execute('''WITH state AS (
                           SELECT DISTINCT ON(sample) sample, area, second, units
                           FROM revisions WHERE seq<=%s ORDER BY sample, seq DESC
                         ), grouped AS (
                           SELECT area, (second/60)*60 AS minute, count(*) AS n, sum(units) AS total
                           FROM state WHERE units IS NOT NULL
                           GROUP BY area, minute
                         )
                         SELECT area, minute, n, total FROM grouped
                         WHERE (%s::text IS NULL OR (area, minute) > (%s, %s))
                         ORDER BY area, minute LIMIT %s''',
                      (water, after_area, after_area, after_minute, limit)).fetchall()


def bucket_count(db, water):
    return db.execute('''WITH state AS (
                           SELECT DISTINCT ON(sample) area, second, units
                           FROM revisions WHERE seq<=%s ORDER BY sample, seq DESC
                         )
                         SELECT count(*) AS n FROM (
                           SELECT area, (second/60)*60 AS minute
                           FROM state WHERE units IS NOT NULL GROUP BY area, minute
                         ) AS buckets''', (water,)).fetchone()['n']
