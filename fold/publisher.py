import json

from fold.shared import STREAM, Stores, message_bus
from fold.workloop import forever


def events(db, marker, limit):
    """按全局接收号顺序返回修订与合并事件，跨表取连续的前 limit 条。

    两类事件共用 write_clock 的全局接收号。分别查两张表再归并会在批次边界
    丢号（一张表占满限额时另一张表的低序号事件被跳过），因此这里用一条
    UNION ALL 全局排序，保证任何 marker 之后返回的都是连续的 seq 前缀。
    """
    rows = db.execute('''WITH joined AS (
                           SELECT seq, rev, body, previous, digest,
                                  'revision'::text AS kind FROM revisions
                           UNION ALL
                           SELECT seq, primary_rev AS rev, body, previous, digest,
                                  'merge'::text AS kind FROM merges
                         )
                         SELECT seq, rev, body, previous, digest, kind FROM joined
                         WHERE seq>%s ORDER BY seq LIMIT %s''', (marker, limit)).fetchall()
    for row in rows:
        if row['kind'] == 'merge':
            body = row['body']
            # 合并事件的规范化正文与接收时 checksum 的输入保持一致
            row['body'] = dict(kind='merge', token=body['token'],
                               primary=body['primary'],
                               secondary=body['secondary'],
                               primary_rev=row['rev'],
                               secondary_rev=body['secondary_rev'],
                               area=body['area'], second=body['second'],
                               units=body['units'])
    return rows


def publish(stores, bus):
    with stores.journal.connection() as db:
        marker = db.execute('SELECT water FROM emitted FOR UPDATE').fetchone()['water']
        rows = events(db, marker, limit=32)
        for row in rows:
            bus.xadd(STREAM, {'event': json.dumps(row, separators=(',', ':'))})
        if rows:
            db.execute('UPDATE emitted SET water=%s', (rows[-1]['seq'],))
    return bool(rows)


if __name__ == '__main__':
    stores, bus = Stores(size=2), message_bus()
    forever(lambda: publish(stores, bus))
