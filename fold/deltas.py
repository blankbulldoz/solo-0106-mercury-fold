from collections import defaultdict


def contributions(before, after):
    changes = defaultdict(lambda: [0, 0])
    for sample, sign in ((before, -1), (after, 1)):
        if sample and sample['units'] is not None:
            key = sample['area'], sample['second'] // 60 * 60
            changes[key][0] += sign
            changes[key][1] += sign * sample['units']
    return {key: change for key, change in changes.items() if change != [0, 0]}


def membership(before, after):
    moves = {}
    if before and before['units'] is not None:
        moves[(before['area'], before['second'] // 60 * 60)] = None
    if after and after['units'] is not None:
        moves[(after['area'], after['second'] // 60 * 60)] = after['units']
    return moves
