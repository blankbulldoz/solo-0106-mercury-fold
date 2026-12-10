from exercise.client import START


def sample(key, rev=0, area='estuary', offset=50, units=12):
    return dict(sample=key, token=f'{key}.{rev}', expect=rev, area=area, second=START + offset, units=units)


def input_for(prefix, worker, index):
    previous, phase = divmod(index, 4)
    name = f'{prefix}-{worker}-{previous}'
    home = f'{prefix}-low'
    away = f'{prefix}-high'
    return (
        sample(name, 0, home, 58, (previous % 7) - 3),
        sample(name, 1, away, 60, 7),
        sample(name, 2, home, 119, -5),
        sample(name, 3, home, 119, None),
    )[phase]
