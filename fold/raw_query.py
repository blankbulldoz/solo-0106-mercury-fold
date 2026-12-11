def buckets(db, water, area=None, start=0, end=4_102_444_800):
    # 修订与合并共用全局接收号；一个合并只有一条 seq，因此任意水位看到的
    # 要么是合并前的两个样本，要么是合并后的主号，不会出现中间态。
    # 被并入主号的副号在合并水位及以后整体退出有效样本集合；主号自己的
    # 合并行 primary_sample=自己，不会命中按 secondary_sample 的排除条件。
    return db.execute('''WITH changed AS (
                           SELECT seq, sample, area, second, units FROM revisions WHERE seq<=%s
                           UNION ALL
                           SELECT seq, primary_sample AS sample, area, second, units
                           FROM merges WHERE seq<=%s
                         ),
                         state AS (
                           SELECT DISTINCT ON(c.sample) c.sample, c.area, c.second, c.units
                           FROM changed c
                           WHERE NOT EXISTS (
                             SELECT 1 FROM merges m
                             WHERE m.secondary_sample=c.sample AND m.seq<=%s)
                           ORDER BY c.sample, c.seq DESC
                         )
                         SELECT area, (second/60)*60 AS minute, count(*) AS n, sum(units) AS total
                         FROM state WHERE units IS NOT NULL AND second >= %s AND second < %s
                           AND (%s::text IS NULL OR area=%s)
                         GROUP BY area, minute ORDER BY area, minute''',
                      (water, water, water, start, end, area, area)).fetchall()
