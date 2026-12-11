from fold.operator_log import timeline
from fold.proofs import recent
from fold.revisions import water
from fold.roll_query import cursor
from fold.settings import settings
from fold.waiting import registry


def panel(stores):
    with stores.journal.connection() as source, stores.rollup.connection() as rollup:
        sent = source.execute('SELECT water FROM emitted').fetchone()['water']
        mark = cursor(rollup)
        return dict(route=settings(source), source_water=water(source), sent_water=sent,
                    rollup_water=mark['water'], duplicates=mark['duplicates'],
                    last_proof=recent(source), timeline=timeline(source),
                    waits=registry.snapshot())
