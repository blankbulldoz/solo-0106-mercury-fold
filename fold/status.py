import psycopg

from fold.operator_log import timeline
from fold.proofs import recent
from fold.reclaim import latest_summary
from fold.revisions import water
from fold.roll_query import cursor
from fold.settings import settings


def panel(stores):
    with stores.journal.connection() as source, stores.rollup.connection() as rollup:
        sent = source.execute('SELECT water FROM emitted').fetchone()['water']
        mark = cursor(rollup)
        try:
            reclaim = latest_summary(source)
        except psycopg.Error:
            # 回收计划表尚未建立时（旧库未重启迁移）不影响状态页其余信息。
            source.rollback()
            reclaim = None
        return dict(route=settings(source), source_water=water(source), sent_water=sent,
                    rollup_water=mark['water'], duplicates=mark['duplicates'],
                    last_proof=recent(source), timeline=timeline(source), reclaim=reclaim)
