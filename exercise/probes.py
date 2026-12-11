import json
import sys
from uuid import uuid4

from exercise.client import call, catchup, edit, inspect, panel, until
from exercise.pattern import sample
from fold.shared import STREAM, message_bus


def report():
    prefix = 'scope-' + uuid4().hex[:9]
    first = sample(prefix, area=prefix, offset=59, units=11)
    moved = sample(prefix, 1, area=prefix, offset=60, units=-4)
    removed = sample(prefix, 2, area=prefix, offset=60, units=None)
    before = call('/v1/revisions', first, code=201)
    retry = call('/v1/revisions', first)
    stale = call('/v1/revisions', dict(first, token=f'{prefix}.stale'), code=409)
    reuse = call('/v1/revisions', dict(first, units=90), code=409)
    assert retry == dict(before, replay=True) and stale['code'] == 'stale_revision' and reuse['code'] == 'token_reused'
    catchup(before['seq'])
    edit(hold=True)
    try:
        correction = call('/v1/revisions', moved, code=201)
        end = call('/v1/revisions', removed, code=201)
        until(panel, lambda current: current['sent_water'] >= end['seq'])
        pending = call('/v1/proofs', {'at': end['seq']}, code=201)
        blocked = call('/v1/route', dict(lane='rollup' if panel()['route']['lane']=='journal' else 'journal',
                                        epoch=panel()['route']['epoch'],certificate=pending['id']), code=409)
        unavailable = inspect('rollup', prefix, minimum=end['seq'], code=425)
        assert pending['status'] == 'pending' and blocked['code'] == 'certificate_required'
        assert unavailable['water'] < end['seq']
    finally:
        edit(hold=False)
    catchup(end['seq'])
    comparison = {}
    for stage, water, units in [('receive', before['seq'], 11), ('move', correction['seq'], -4), ('withdraw', end['seq'], None)]:
        source = inspect('journal', prefix, at=water)['buckets']
        rollup = inspect('rollup', prefix, at=water)['buckets']
        assert source == rollup and [row['total'] for row in rollup] == ([] if units is None else [units])
        assert [(row['median'], row['p95']) for row in rollup] == ([] if units is None else [(units, units)])
        comparison[stage] = dict(water=water, buckets=rollup)
    healed = call('/v1/proofs', {'at': end['seq']}, code=201)
    versions = call('/v1/revisions', sample=prefix)['rows']
    assert healed['passed'] and [item['seq'] for item in versions] == [before['seq'], correction['seq'], end['seq']]
    duplicates = panel()['duplicates']
    message_bus().xadd(STREAM, {'event': json.dumps(versions[0])})
    caught = until(panel, lambda current: current['duplicates'] > duplicates)
    assert inspect('rollup', prefix, at=end['seq'])['buckets'] == []
    return dict(retry=retry, stale=stale, reuse=reuse, pending=pending['status'], blocked=blocked['code'],
                unavailable=unavailable, comparable=healed['passed'], sent=caught['sent_water'],
                applied=caught['rollup_water'], duplicates_before=duplicates, duplicates_after=caught['duplicates'],
                sample_revisions=len(versions), snapshots=comparison)


if __name__ == '__main__':
    result = report()
    if len(sys.argv) > 1:
        result = {key: result[key] for key in sys.argv[1:]}
    print(json.dumps(result, ensure_ascii=False))
