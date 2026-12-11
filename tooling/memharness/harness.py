"""本地无 Docker 演练：用内存库执行 fold 真实模块。

生产环境使用两台 PostgreSQL 与 Redis；本沙箱里没有这些进程，因此这里用一个
仅实现 fold 所用 SQL 子集的内存连接池，配合 fakeredis 的 Streams，让
fold.api / fold.publisher / fold.calculator 原封不动地跑起来。

内存库用字典索引复刻主键/唯一约束与常用查询，事务锁模拟 FOR UPDATE 的串行化。
"""
import threading
from contextlib import contextmanager
from datetime import datetime, timezone

from psycopg.types.json import Jsonb as RealJsonb

from fold import shared


def _now():
    return datetime.now(timezone.utc)


class Jsonb(RealJsonb):
    def __init__(self, value):
        super().__init__(value)
        self.obj = value


def unwrap(value):
    if isinstance(value, RealJsonb):
        return unwrap(value.obj)
    if isinstance(value, dict):
        return {k: unwrap(v) for k, v in value.items()}
    if isinstance(value, list):
        return [unwrap(v) for v in value]
    return value


class InMemoryDB:
    def __init__(self, kind):
        self.kind = kind
        self.lock = threading.RLock()
        # 模拟 PostgreSQL 事务：一个 connection() 代码块持锁到提交，
        # FOR UPDATE 的行锁由此在整个事务期间串行化并发写入；用可重入锁，
        # 因为 fold 同一线程会嵌套打开连接（如 panel 内再读两侧库）
        self.txn_lock = threading.RLock()
        self.write_clock = {'water': 0, 'digest': '0' * 64}
        self.emitted = {'water': 0}
        self.revisions = []                       # 按 seq 顺序
        self.rev_by_token = {}
        self.rev_by_sample = {}                   # sample -> [rows]
        self.merges = []
        self.merge_by_token = {}
        self.merge_primary = {}                   # sample -> [rows]
        self.merge_secondary = {}                 # sample -> [rows]
        self.application = {}
        self.bucket_step = []
        self.bucket_last = {}                    # (area, minute) -> last step row
        self.bucket_by_key = {}                  # (area, minute) -> [steps]
        self.applied_cursor = {'water': 0, 'redis_id': '0-0', 'duplicates': 0}
        self.settings = dict(lane='journal', epoch=1, edition=1,
                             query_delay_ms=0, hold=False, max_lag=8)
        self.certificates = []
        self.operators = []
        self._cert_id = 0
        self._op_id = 0

    def execute(self, sql, params=None):
        params = params or ()
        s = ' '.join(sql.split())
        with self.lock:
            return Cursor(self._route(s, params, sql))

    def _route(self, s, p, raw):
        if s.startswith('SELECT water, digest FROM write_clock FOR UPDATE'):
            return [dict(self.write_clock)]
        if s.startswith('UPDATE write_clock'):
            self.write_clock['water'], self.write_clock['digest'] = p
            return []
        if s.startswith('SELECT water FROM write_clock'):
            return [{'water': self.write_clock['water']}]
        if s.startswith('SELECT water FROM emitted'):
            return [dict(self.emitted)]
        if s.startswith('UPDATE emitted'):
            self.emitted['water'] = p[0]
            return []
        # ---------- revisions ----------
        if s.startswith('SELECT seq, rev, body FROM revisions WHERE token'):
            r = self.rev_by_token.get(p[0])
            return [{'seq': r['seq'], 'rev': r['rev'], 'body': r['body']}] if r else []
        if s.startswith('SELECT seq, sample, rev, area, second, units FROM revisions WHERE sample'):
            rows = self.rev_by_sample.get(p[0], [])
            return [dict(rows[-1])] if rows else []
        if s.startswith('INSERT INTO revisions'):
            seq, token, sample, rev, area, second, units, body, previous, digest = p
            row = dict(seq=seq, token=token, sample=sample, rev=rev, area=area,
                       second=second, units=units, body=unwrap(body),
                       previous=unwrap(previous), digest=digest)
            self.revisions.append(row)
            self.rev_by_token[token] = row
            self.rev_by_sample.setdefault(sample, []).append(row)
            return []
        if s.startswith('SELECT seq, rev, body, previous, digest FROM revisions WHERE seq>'):
            after, sample, _s2, limit = p
            if sample is None:
                rows = [dict(r, kind=None) for r in self.revisions if r['seq'] > after][:limit]
            else:
                rows = [dict(r, kind=None) for r in self.rev_by_sample.get(sample, [])
                        if r['seq'] > after][:limit]
            return rows
        if 'WITH joined AS' in raw:
            after, limit = p
            joined = [dict(seq=r['seq'], rev=r['rev'], body=r['body'],
                           previous=r['previous'], digest=r['digest'], kind='revision')
                      for r in self.revisions if r['seq'] > after]
            joined += [dict(seq=m['seq'], rev=m['primary_rev'], body=m['body'],
                            previous=m['previous'], digest=m['digest'], kind='merge')
                       for m in self.merges if m['seq'] > after]
            joined.sort(key=lambda e: e['seq'])
            return joined[:limit]
        # ---------- merges ----------
        if s.startswith('SELECT seq, primary_rev AS rev, body FROM merges WHERE token'):
            m = self.merge_by_token.get(p[0])
            return [{'seq': m['seq'], 'rev': m['primary_rev'], 'body': m['body']}] if m else []
        if 'FROM merges WHERE primary_sample' in s and 'LIMIT 1' in s and 'SELECT seq, primary_sample' in s:
            rows = self.merge_primary.get(p[0], [])
            if not rows:
                return []
            m = rows[-1]
            return [{'seq': m['seq'], 'sample': m['primary_sample'], 'rev': m['primary_rev'],
                     'area': m['area'], 'second': m['second'], 'units': m['units']}]
        if s.startswith('SELECT seq FROM merges WHERE secondary_sample'):
            rows = self.merge_secondary.get(p[0], [])
            return [{'seq': rows[0]['seq']}] if rows else []
        if s.startswith('SELECT 1 FROM merges WHERE secondary_sample'):
            return [{'1': 1}] if self.merge_secondary.get(p[0]) else []
        if s.startswith('INSERT INTO merges'):
            (seq, token, ps, ss, pr, sr, area, second, units, body, previous, digest) = p
            row = dict(seq=seq, token=token, primary_sample=ps, secondary_sample=ss,
                       primary_rev=pr, secondary_rev=sr, area=area, second=second,
                       units=units, body=unwrap(body), previous=unwrap(previous), digest=digest)
            self.merges.append(row)
            self.merge_by_token[token] = row
            self.merge_primary.setdefault(ps, []).append(row)
            self.merge_secondary.setdefault(ss, []).append(row)
            return []
        if s.startswith('SELECT seq, primary_rev AS rev, body, previous, digest FROM merges'):
            after, sample, _a, _b, limit = p
            if sample is None:
                rows = self.merges
            else:
                rows = (self.merge_primary.get(sample, [])
                        + [m for m in self.merge_secondary.get(sample, [])
                           if m not in self.merge_primary.get(sample, [])])
                rows.sort(key=lambda m: m['seq'])
            return [dict(seq=m['seq'], rev=m['primary_rev'], body=m['body'],
                         previous=m['previous'], digest=m['digest'])
                    for m in rows if m['seq'] > after][:limit]
        if s.startswith('SELECT MIN(seq) AS seq FROM merges'):
            rows = self.merge_secondary.get(p[0], [])
            return [{'seq': min((m['seq'] for m in rows), default=0)}]
        if s.startswith('SELECT count(*) AS n, coalesce(max(seq),0) AS last_seq FROM merges'):
            return [{'n': len(self.merges),
                     'last_seq': max((m['seq'] for m in self.merges), default=0)}]
        if 'WITH changed AS' in raw:
            return self._raw_buckets(p)
        # ---------- rollup ----------
        if s.startswith('SELECT water, redis_id, duplicates FROM applied_cursor'):
            return [dict(self.applied_cursor)]
        if s.startswith('SELECT water FROM applied_cursor FOR UPDATE'):
            return [{'water': self.applied_cursor['water']}]
        if s.startswith('SELECT digest FROM application WHERE seq'):
            d = self.application.get(p[0])
            return [{'digest': d['digest']}] if d else []
        if s.startswith('UPDATE applied_cursor SET redis_id'):
            self.applied_cursor['redis_id'] = p[0]
            self.applied_cursor['duplicates'] += 1
            return []
        if s.startswith('INSERT INTO application VALUES'):
            self.application[p[0]] = {'seq': p[0], 'token': p[1], 'digest': p[2]}
            return []
        if 'FROM bucket_step WHERE area' in s and 'ORDER BY seq DESC LIMIT 1' in s:
            area, minute = p
            row = self.bucket_last.get((area, minute))
            return [dict(row)] if row else []
        if s.startswith('INSERT INTO bucket_step VALUES'):
            area, minute, seq, n, total = p
            row = dict(area=area, minute=minute, seq=seq, n=n, total=total)
            self.bucket_step.append(row)
            self.bucket_last[(area, minute)] = row
            self.bucket_by_key.setdefault((area, minute), []).append(row)
            return []
        if s.startswith('UPDATE applied_cursor SET water'):
            self.applied_cursor['water'], self.applied_cursor['redis_id'] = p
            return []
        if 'FROM bucket_step WHERE seq<=' in s:
            return self._roll_buckets(p)
        # ---------- settings / proofs / handoff ----------
        if s.startswith('SELECT lane, epoch, edition, query_delay_ms, hold, max_lag FROM settings'):
            return [dict(self.settings)]
        if s.startswith('UPDATE settings SET lane'):
            self.settings['lane'] = p[0]
            self.settings['epoch'] += 1
            return []
        if s.startswith('UPDATE settings SET edition'):
            delay, hold, lag = p
            self.settings.update(edition=self.settings['edition'] + 1,
                                 query_delay_ms=delay, hold=hold, max_lag=lag)
            return []
        if s.startswith('INSERT INTO certificates'):
            epoch, water, passed, details = p
            self._cert_id += 1
            row = {'id': self._cert_id, 'epoch': epoch, 'water': water,
                   'passed': passed, 'details': unwrap(details)}
            self.certificates.append(row)
            return [dict(row)]
        if s.startswith('SELECT * FROM certificates WHERE id'):
            return [dict(c) for c in self.certificates if c['id'] == p[0]]
        if s.startswith('SELECT id, epoch, water, passed, details FROM certificates ORDER BY id DESC'):
            return [dict(self.certificates[-1])] if self.certificates else []
        if s.startswith('SELECT digest FROM revisions WHERE seq'):
            r = next((x for x in self.revisions if x['seq'] == p[0]), None)
            return [{'digest': r['digest']}] if r else []
        if s.startswith('SELECT digest FROM merges WHERE seq'):
            m = next((x for x in self.merges if x['seq'] == p[0]), None)
            return [{'digest': m['digest']}] if m else []
        if s.startswith('INSERT INTO operators'):
            self._op_id += 1
            self.operators.append({'id': self._op_id, 'kind': p[0],
                                   'details': unwrap(p[1]), 'made_at': _now()})
            return []
        if s.startswith('SELECT id, kind, details, made_at FROM operators'):
            return [dict(o) for o in reversed(self.operators[-16:])]
        if s.startswith('SELECT 1'):
            return [{'1': 1}]
        raise AssertionError(f'unhandled SQL: {s}')

    def _latest_states(self, water):
        # 与 raw_query 的 NOT EXISTS 等价：以副号身份被并入的样本退出集合
        frozen = {m['secondary_sample'] for m in self.merges if m['seq'] <= water}
        changed = {}

        def put(sample, seq, area, second, units):
            if sample not in changed or seq > changed[sample]['seq']:
                changed[sample] = dict(seq=seq, area=area, second=second, units=units)

        for r in self.revisions:
            if r['seq'] <= water and r['sample'] not in frozen:
                put(r['sample'], r['seq'], r['area'], r['second'], r['units'])
        for m in self.merges:
            if m['seq'] <= water:
                put(m['primary_sample'], m['seq'], m['area'], m['second'], m['units'])
        return changed

    def _raw_buckets(self, p):
        water, _w2, _w3, start, end, area, _a2 = p
        states = self._latest_states(water)
        agg = {}
        for st in states.values():
            if st['units'] is None or not (start <= st['second'] < end):
                continue
            if area is not None and st['area'] != area:
                continue
            key = (st['area'], st['second'] // 60 * 60)
            n, total = agg.get(key, (0, 0))
            agg[key] = (n + 1, total + st['units'])
        return [dict(area=a, minute=m, n=n, total=t) for (a, m), (n, t) in sorted(agg.items())]

    def _roll_buckets(self, p):
        water, start, end, area, _a2 = p
        out = []
        for (a, minute), steps in self.bucket_by_key.items():
            if not (start <= minute < end) or (area is not None and a != area):
                continue
            visible = [b for b in steps if b['seq'] <= water]
            if not visible:
                continue
            b = visible[-1]
            if b['n'] > 0:
                out.append(dict(area=a, minute=minute, n=b['n'], total=b['total']))
        out.sort(key=lambda r: (r['area'], r['minute']))
        return out


class Cursor:
    def __init__(self, rows):
        self._rows = rows
        self._i = 0

    def fetchone(self):
        if self._i < len(self._rows):
            row = self._rows[self._i]
            self._i += 1
            return {k: unwrap(v) for k, v in row.items()}
        return None

    def fetchall(self):
        rows = self._rows[self._i:]
        self._i = len(self._rows)
        return [{k: unwrap(v) for k, v in row.items()} for row in rows]


class Pool:
    def __init__(self, db):
        self.db = db

    @contextmanager
    def connection(self):
        self.db.txn_lock.acquire()
        try:
            yield self.db
        finally:
            self.db.txn_lock.release()


class FakeStores:
    def __init__(self):
        self.journal = Pool(InMemoryDB('journal'))
        self.rollup = Pool(InMemoryDB('rollup'))


def install():
    stores = FakeStores()
    shared.Stores = lambda *a, **k: stores
    return stores
