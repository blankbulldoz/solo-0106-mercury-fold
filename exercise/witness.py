from collections import defaultdict
from math import ceil


def tally(confirmed):
    latest = {}
    for row in sorted(confirmed, key=lambda item: item['receipt']['seq']):
        body = row['body']
        latest[body['sample']] = body
    counts = defaultdict(lambda: [0, 0])
    for body in latest.values():
        if body['units'] is None:
            continue
        minute = body['second'] - body['second'] % 60
        bucket = counts[body['area'], minute]
        bucket[0] += 1
        bucket[1] += body['units']
    return [dict(area=area, minute=minute, n=n, total=total)
            for (area, minute), (n, total) in sorted(counts.items())]


def p99(items):
    durations = sorted(round((item['end'] - item['start']) * 1000, 3) for item in items)
    return durations[ceil(len(durations) * .99) - 1]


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
