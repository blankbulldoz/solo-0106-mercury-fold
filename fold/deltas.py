from collections import defaultdict


def contributions(before, after):
    changes = defaultdict(lambda: dict(n=0, total=0, added=[], removed=[]))
    for sample, sign in ((before, -1), (after, 1)):
        if sample and sample['units'] is not None:
            key = sample['area'], sample['second'] // 60 * 60
            change = changes[key]
            change['n'] += sign
            change['total'] += sign * sample['units']
            (change['added'] if sign > 0 else change['removed']).append(sample['units'])
    return {key: change for key, change in changes.items() if change['n'] or change['total']}
