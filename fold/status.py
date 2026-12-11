from fold.operator_log import timeline
from fold.proofs import recent
from fold.revisions import water
from fold.roll_query import cursor
from fold.settings import settings


def panel(stores):
    with stores.journal.connection() as source, stores.rollup.connection() as rollup:
        sent = source.execute('SELECT water FROM emitted').fetchone()['water']
        mark = cursor(rollup)
        merges = source.execute('SELECT count(*) AS n, coalesce(max(seq),0) AS last_seq FROM merges').fetchone()
        return dict(route=settings(source), source_water=water(source), sent_water=sent,
                    rollup_water=mark['water'], duplicates=mark['duplicates'],
                    merge_count=merges['n'], merge_water=merges['last_seq'],
                    last_proof=recent(source), timeline=timeline(source))
