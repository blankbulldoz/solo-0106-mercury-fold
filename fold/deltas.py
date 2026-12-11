from collections import defaultdict


def _entry(sample, sign, changes):
    if sample and sample['units'] is not None:
        key = sample['area'], sample['second'] // 60 * 60
        changes[key][0] += sign
        changes[key][1] += sign * sample['units']


def contributions(before, after):
    changes = defaultdict(lambda: [0, 0])
    _entry(before, -1, changes)
    _entry(after, 1, changes)
    return {key: change for key, change in changes.items() if change != [0, 0]}


def merge_contributions(previous, body):
    """合并：撤掉主号旧读数与副号旧读数，按操作员指定值登记主号新读数。

    previous 形如 {"primary": {...}, "secondary": {...}}；
    一条合并只产生这一组净变化，重复应用不会再次扣减或补记。
    """
    changes = defaultdict(lambda: [0, 0])
    for sample in (previous['primary'], previous['secondary']):
        _entry(sample, -1, changes)
    _entry(body, 1, changes)
    return {key: change for key, change in changes.items() if change != [0, 0]}
