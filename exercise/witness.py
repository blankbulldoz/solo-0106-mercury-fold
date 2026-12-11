from collections import defaultdict
from math import ceil


def rank(n, percent):
    """Return the 1-based ascending rank ceil(percent * n) using exact integers."""
    return (n * percent + 99) // 100


def quantiles(values):
    """Median (p50) and P95 of the values, ascending, rank ceil(p*n), empty -> None."""
    ordered = sorted(values)
    if not ordered:
        return None, None
    n = len(ordered)
    return ordered[rank(n, 50) - 1], ordered[rank(n, 95) - 1]


def tally(confirmed):
    latest = {}
    for row in sorted(confirmed, key=lambda item: item['receipt']['seq']):
        body = row['body']
        latest[body['sample']] = body
    return summarize(latest.values())


def summarize(bodies):
    groups = defaultdict(list)
    for body in bodies:
        if body['units'] is None:
            continue
        minute = body['second'] - body['second'] % 60
        groups[body['area'], minute].append(body['units'])
    rows = []
    for (area, minute), values in sorted(groups.items()):
        median, p95 = quantiles(values)
        rows.append(dict(area=area, minute=minute, n=len(values), total=sum(values),
                         median=median, p95=p95))
    return rows


def at_water(confirmed, water):
    """Latest body per sample among receipts whose seq is at or below the water."""
    latest = {}
    for row in sorted(confirmed, key=lambda item: item['receipt']['seq']):
        if row['receipt']['seq'] <= water:
            latest[row['body']['sample']] = row['body']
    return summarize(latest.values())


def p99(items):
    durations = sorted(round((item['end'] - item['start']) * 1000, 3) for item in items)
    return durations[ceil(len(durations) * .99) - 1]


def p95(values):
    ordered = sorted(values)
    return ordered[ceil(len(ordered) * .95) - 1] if ordered else None


def windows(rows, transitions):
    evidence = {}
    for name, (start, end) in transitions.items():
        before = sum(start - .3 <= row['end'] < start for row in rows)
        overlaps = sum(row['start'] <= end and row['end'] >= start for row in rows)
        after = sum(end < row['start'] <= end + .3 for row in rows)
        if min(before, overlaps, after) == 0:
            raise RuntimeError(f'{name} lacked concurrent evidence: {before}/{overlaps}/{after}')
        evidence[name] = dict(before=before, overlapping=overlaps, after=after)
    return evidence
