"""对线上折汞入口执行一轮八路并发验收（每轮受 45s 预算约束）。

编排顺序：
  配置旧延时 -> 启动 8 路持续写入 -> 等锚点样本四个里程碑回执 ->
  提交跨操作旧读（420ms 在途延时）-> W1 正切（核验凭据+换路）->
  4 个固定水位中途读 + W1 同窗口新读 -> W2 热重载（延时归零、版本+1）->
  W2 同窗口新读 -> W3 回切 -> W3 同窗口新读 -> 停写 ->
  拉全量回执链交叉核对 -> 追平滚算 -> 双侧收尾读。
所有时刻都以同一 monotonic 时钟的相对秒记录，供重叠判定。
"""

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from threading import Event, Lock
from time import monotonic, sleep
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import uuid4

from exercise.acceptance import (
    WINDOW_FORWARD,
    WINDOW_LABELS,
    WINDOW_RELOAD,
    WINDOW_ROLLBACK,
    SCHEMA,
)
from exercise.acceptance.core import find_window_first_writes
from exercise.acceptance.pattern import (
    DEFAULT_BUDGET_SECONDS,
    DEFAULT_WRITERS,
    OLD_READ_DELAY_MS,
    cycle_events,
    window_params,
)


class AcceptanceError(RuntimeError):
    """现场运行无法产出可判定的验收输入（连接失败、协议不符、预算耗尽等）。"""


class AcceptanceTimeout(AcceptanceError):
    pass


class Deadline:
    def __init__(self, seconds):
        self.end = monotonic() + float(seconds)
        self.seconds = float(seconds)

    def left(self):
        return max(0.0, self.end - monotonic())

    def check(self, what=''):
        if monotonic() >= self.end:
            raise AcceptanceTimeout(f'超过 {self.seconds:.0f}s 检查预算（{what}）')


def _iso_wall(epoch_seconds):
    return datetime.fromtimestamp(epoch_seconds, tz=timezone.utc).isoformat(timespec='milliseconds')


def http_call(base, method, path, body=None, params=None, timeout=6.0):
    """发起一次 HTTP 调用，返回 code/packet 与同一时钟下的起止时刻。"""
    url = base.rstrip('/') + path
    if params:
        clean = {k: v for k, v in params.items() if v is not None}
        url += '?' + urlencode(clean)
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode('utf-8')
        headers['Content-Type'] = 'application/json'
    request = Request(url, data=data, headers=headers, method=method)
    t0m, t0w = monotonic(), time.time()
    try:
        with urlopen(request, timeout=timeout) as response:
            raw = response.read()
            code = response.status
    except HTTPError as exc:
        raw = exc.read()
        code = exc.code
    except URLError as exc:
        raise AcceptanceError(f'无法连接线上入口 {url}: {exc.reason}') from exc
    t1m, t1w = monotonic(), time.time()
    try:
        packet = json.loads(raw.decode('utf-8'))
    except (UnicodeDecodeError, json.JSONDecodeError):
        packet = {'_raw': raw.decode('utf-8', 'replace')[:500]}
    return dict(code=code, packet=packet, t0m=t0m, t1m=t1m, t0w=t0w, t1w=t1w)


class Book:
    """线程安全的写入行与锚点里程碑登记。"""

    def __init__(self):
        self.lock = Lock()
        self.rows = []
        self.anchor = {}
        self.anchor_ready = Event()

    def add(self, row):
        with self.lock:
            self.rows.append(row)
            if row.get('worker') == 0 and row.get('cycle') == 0 and row.get('role') in (
                    'm59', 'm60', 'mneg', 'mwd'):
                self.anchor[row['role']] = row['seq']
                if row['role'] == 'mwd':
                    self.anchor_ready.set()

    def snapshot(self):
        with self.lock:
            return list(self.rows)

    def max_seq(self):
        with self.lock:
            seqs = [r['seq'] for r in self.rows if r.get('seq')]
            return max(seqs) if seqs else 0


class LiveRunner:
    def __init__(self, api_base, writers=DEFAULT_WRITERS, max_seconds=DEFAULT_BUDGET_SECONDS,
                 log=print):
        self.base = api_base.rstrip('/')
        self.writers = writers
        self.deadline = Deadline(max_seconds)
        self.log = log
        self.t0 = monotonic()
        self.wall0 = time.time()
        self.run_id = 'acc-' + uuid4().hex[:10]
        self.prefix = self.run_id
        self.wparams = window_params(self.prefix)
        self.book = Book()
        self.stop = Event()
        self.io_pool = ThreadPoolExecutor(max_workers=12, thread_name_prefix='acc-read')
        self.wpool = ThreadPoolExecutor(max_workers=writers, thread_name_prefix='acc-write')
        self.generations = {}
        self.windows = {}
        self.reads = {}
        self.order_counter = 0
        self.initial_route = None
        self.restore_info = {}

    # -- 时间与证据辅助 -----------------------------------------------------

    def rel(self, moment):
        return round(moment - self.t0, 3)

    def log_line(self, text):
        self.log(f'[acceptance {self.rel(monotonic()):6.2f}s] {text}')

    def get_panel(self):
        self.deadline.check('panel')
        result = http_call(self.base, 'GET', '/v1/panel', timeout=5)
        if result['code'] != 200:
            raise AcceptanceError(f'panel 失败 HTTP {result["code"]}: {result["packet"]}')
        return result['packet']

    def post_settings(self, **changes):
        panel = self.get_panel()
        edition = changes.pop('edition', panel['route']['edition'])
        result = http_call(self.base, 'POST', '/v1/reload',
                           body=dict(edition=edition, **changes), timeout=6)
        if result['code'] != 200:
            raise AcceptanceError(f'reload 失败 HTTP {result["code"]}: {result["packet"]}')
        return result['packet']

    def capture_read(self, rid, kind, path, params, order, window=None,
                     expected_generation=None, retry_425=0.0):
        """发起读并构造证据；425 时在 retry_425 秒预算内重试。"""
        start_m = start_w = None
        attempts = 0
        wait_deadline = monotonic() + retry_425
        while True:
            self.deadline.check(f'read {rid}')
            result = http_call(self.base, 'GET', path, params=params, timeout=6)
            if start_m is None:
                start_m, start_w = result['t0m'], result['t0w']
            attempts += 1
            if result['code'] == 200:
                packet = result['packet']
                evidence = dict(
                    id=rid, order=order, kind=kind, window=window, path=path,
                    params=dict(params), status=200, attempts=attempts,
                    t_start=self.rel(start_m), t_end=self.rel(result['t1m']),
                    wall_start=_iso_wall(start_w), wall_end=_iso_wall(result['t1w']),
                    declared={key: packet.get(key) for key in
                              ('lane', 'epoch', 'edition', 'query_delay_ms', 'water')},
                    buckets=packet.get('buckets', []))
                if expected_generation:
                    evidence['expected_generation'] = dict(expected_generation)
                self.reads[rid] = evidence
                return evidence
            if result['code'] == 425 and monotonic() < wait_deadline and self.deadline.left() > 1:
                self.log_line(f'{rid} 遇到 425 water_pending '
                             f'{result["packet"].get("water")}<{result["packet"].get("required")}，重试')
                sleep(0.12)
                continue
            raise AcceptanceError(
                f'读 {rid} 失败 {path} params={params}: HTTP {result["code"]} '
                f'{json.dumps(result["packet"], ensure_ascii=False)[:300]}')

    def submit_read(self, *args, **kwargs):
        return self.io_pool.submit(self.capture_read, *args, **kwargs)

    # -- 写入线程 -----------------------------------------------------------

    def writer(self, worker):
        rows = []
        cycle = 0
        try:
            while not self.stop.is_set():
                for role, body, first in cycle_events(self.prefix, worker, cycle):
                    if self.stop.is_set():
                        return rows
                    self.deadline.check(f'write w{worker} c{cycle} {role}')
                    result = http_call(self.base, 'POST', '/v1/revisions', body=body, timeout=5)
                    if result['code'] not in (200, 201):
                        raise AcceptanceError(
                            f'写入失败 w{worker} {body["sample"]} {role}: '
                            f'HTTP {result["code"]} {result["packet"]}')
                    packet = result['packet']
                    row = dict(
                        worker=worker, cycle=cycle, role=role,
                        kind='first' if first else 'revision',
                        sample=body['sample'], token=body['token'],
                        seq=packet['seq'], rev=packet['rev'],
                        replay=bool(packet.get('replay', False)), code=result['code'],
                        t_start=self.rel(result['t0m']), t_end=self.rel(result['t1m']),
                        wall_start=_iso_wall(result['t0w']),
                        wall_end=_iso_wall(result['t1w']),
                        units=body['units'], second=body['second'], area=body['area'])
                    rows.append(row)
                    self.book.add(row)
                    # 每个通道首笔首写后做一次同令牌重投，验证回执归属（不计入首写证据）。
                    if role == 'm59' and cycle == 0:
                        replay = http_call(self.base, 'POST', '/v1/revisions',
                                           body=body, timeout=5)
                        if replay['code'] != 200 or replay['packet'] != dict(
                                seq=packet['seq'], rev=packet['rev'], replay=True):
                            raise AcceptanceError(
                                f'重投回执不符 w{worker}: {replay["code"]} {replay["packet"]}')
                        rep_row = dict(row, kind='replay', replay=True, code=200,
                                       t_start=self.rel(replay['t0m']),
                                       t_end=self.rel(replay['t1m']),
                                       wall_start=_iso_wall(replay['t0w']),
                                       wall_end=_iso_wall(replay['t1w']))
                        rows.append(rep_row)
                        self.book.add(rep_row)
                    sleep(0.012)
                cycle += 1
        except AcceptanceError:
            raise
        except Exception as exc:  # 线程内异常交给 future.result 抛出
            raise AcceptanceError(f'写入线程 w{worker} 异常: {exc}') from exc
        return rows

    # -- 切换窗口 -----------------------------------------------------------

    def handoff(self, name):
        """核验当前代次并把读路切到另一侧。返回 (route 响应, 控制操作元数据)。"""
        start_m = monotonic()
        last_error = None
        attempts = 0
        for attempt in range(15):
            attempts += 1
            self.deadline.check(f'handoff {name}')
            panel = self.get_panel()
            current = panel['route']
            target = 'rollup' if current['lane'] == 'journal' else 'journal'
            proof = http_call(self.base, 'POST', '/v1/proofs',
                              body=dict(at=panel['rollup_water']), timeout=8)
            if proof['code'] != 201:
                raise AcceptanceError(f'{name} 核验失败: HTTP {proof["code"]} {proof["packet"]}')
            if not proof['packet'].get('passed'):
                raise AcceptanceError(f'{name} 核验凭据未通过: {proof["packet"]}')
            action = dict(lane=target, epoch=current['epoch'],
                          certificate=proof['packet']['id'])
            route = http_call(self.base, 'POST', '/v1/route', body=action, timeout=8)
            if route['code'] == 200:
                end_m = monotonic()
                meta = dict(attempts=attempts, op_start=self.rel(start_m),
                            op_end=self.rel(end_m),
                            operation=f'proof#{proof["packet"]["id"]} + route '
                                     f'{current["lane"]}->{target} epoch '
                                     f'{current["epoch"]}->{current["epoch"] + 1}',
                            proof_id=proof['packet']['id'],
                            from_lane=current['lane'], to_lane=target,
                            from_epoch=current['epoch'], to_epoch=current['epoch'] + 1)
                self.log_line(f'{name} 控制操作完成（{attempts} 次尝试）: '
                              f'{current["lane"]}->{target} epoch '
                              f'{current["epoch"]}->{current["epoch"] + 1}，'
                              f'控制耗时 {end_m - start_m:.3f}s')
                return route['packet'], meta
            if route['code'] == 409 and route['packet'].get('code') == 'certificate_too_old':
                last_error = route['packet']
                self.log_line(f'{name} 凭据过旧，按当前水位重新核验重试')
                sleep(0.05)
                continue
            raise AcceptanceError(f'{name} 换路被拒: HTTP {route["code"]} {route["packet"]}')
        raise AcceptanceError(f'{name} 换路重试耗尽: {last_error}')

    def reload_control(self):
        """热重载控制调用（不含观察窗）。返回 (settings 响应, 元数据)。"""
        start_m = monotonic()
        panel = self.get_panel()
        result = http_call(self.base, 'POST', '/v1/reload',
                           body=dict(edition=panel['route']['edition'], hold=False,
                                     max_lag=32, query_delay_ms=0), timeout=6)
        end_m = monotonic()
        if result['code'] != 200:
            raise AcceptanceError(f'热重载失败: HTTP {result["code"]} {result["packet"]}')
        packet = result['packet']
        meta = dict(attempts=1, op_start=self.rel(start_m), op_end=self.rel(end_m),
                    operation=f'reload edition {panel["route"]["edition"]}->{packet["edition"]} '
                              f'delay {panel["route"]["query_delay_ms"]}->0',
                    from_edition=panel['route']['edition'], to_edition=packet['edition'])
        self.log_line(f'reload 控制操作完成: edition {panel["route"]["edition"]}->'
                      f'{packet["edition"]}，延时归零')
        return packet, meta

    def run_window_phase(self, name, control, lead=0.20, evidence_grace=1.0):
        """打开切换观察窗：先让八路流量在窗内积累，再执行控制操作，

        窗口保持到 Book 中出现与窗口重叠的成功首写为止（lead 已保证通常立即满足）。
        窗口的 start/end 用于并发重叠判定；op_start/op_end 记录控制操作本身。
        """
        label = {'forward': WINDOW_LABELS[WINDOW_FORWARD],
                 'reload': WINDOW_LABELS[WINDOW_RELOAD],
                 'rollback': WINDOW_LABELS[WINDOW_ROLLBACK]}[name]
        w_start_m = monotonic()
        if lead > 0:
            sleep(lead)
        try:
            result, meta = control()
        except Exception:
            w_end_rel = self.rel(monotonic())
            self.windows[name] = dict(label=label, start=self.rel(w_start_m),
                                      end=w_end_rel, op_start=self.rel(w_start_m),
                                      op_end=w_end_rel, attempts=0, operation='failed')
            raise
        w_end_m = monotonic()
        w_start_rel, w_end_rel = self.rel(w_start_m), self.rel(w_end_m)
        deadline = monotonic() + evidence_grace
        chosen_hits = []
        while monotonic() < deadline:
            chosen_hits = find_window_first_writes(self.book.snapshot(),
                                                   w_start_rel, w_end_rel)
            if chosen_hits:
                break
            sleep(0.02)
            w_end_m = monotonic()
            w_end_rel = self.rel(w_end_m)
        window = dict(label=label, start=w_start_rel, end=w_end_rel,
                      op_start=meta.pop('op_start'), op_end=meta.pop('op_end'),
                      **meta)
        self.windows[name] = window
        if chosen_hits:
            best = chosen_hits[0]
            self.log_line(f'窗口 {name} 观察窗 {w_start_rel}-{w_end_rel}s '
                          f'（控制 {window["op_start"]}-{window["op_end"]}s）；'
                          f'重叠成功首写 {len(chosen_hits)}+ 条，保留样例 '
                          f'seq={best["seq"]} worker={best["worker"]} '
                          f'{best["t_start"]}-{best["t_end"]}s')
        else:
            self.log_line(f'窗口 {name} 观察窗 {w_start_rel}-{w_end_rel}s 未捕获重叠首写 ✗')
        return result

    # -- 收尾与恢复 ---------------------------------------------------------

    def fetch_receipts(self, prefix):
        receipts = []
        after = 0
        pages = 0
        while True:
            self.deadline.check('history paging')
            result = http_call(self.base, 'GET', '/v1/revisions',
                               params=dict(after=after, limit=200), timeout=8)
            if result['code'] != 200:
                raise AcceptanceError(f'回执链读取失败: HTTP {result["code"]} {result["packet"]}')
            rows = result['packet'].get('rows', [])
            pages += 1
            for event in rows:
                body = event.get('body') or {}
                if str(body.get('sample', '')).startswith(prefix):
                    receipts.append(dict(seq=event['seq'], rev=event.get('rev'), body=body))
            if not rows:
                break
            after = rows[-1]['seq']
            if pages >= 80:
                raise AcceptanceError('回执分页超过 80 页，停止以防失控')
        return receipts, pages

    def catchup(self, water, wait_timeout=15.0):
        deadline = monotonic() + min(wait_timeout, self.deadline.left() - 1.0)
        last = None
        while monotonic() < deadline:
            panel = self.get_panel()
            last = panel
            if panel['rollup_water'] >= water:
                return panel
            sleep(0.1)
        raise AcceptanceError(f'滚算侧追平超时: 需要 {water}，最后状态 {last}')

    def restore_online_entry(self):
        """尽最大努力把入口恢复到开跑时的读源与零延时，保证线上入口可用。"""
        info = dict(attempted=True)
        try:
            panel = self.get_panel()
            route = panel['route']
            info['route_before'] = {k: route.get(k) for k in
                                    ('lane', 'epoch', 'edition', 'query_delay_ms', 'max_lag', 'hold')}
            if route.get('query_delay_ms') != 0 or route.get('hold') is not False \
                    or route.get('max_lag') != 32:
                http_call(self.base, 'POST', '/v1/reload',
                          body=dict(edition=route['edition'], hold=False, max_lag=32,
                                    query_delay_ms=0), timeout=6)
            panel = self.get_panel()
            route = panel['route']
            if self.initial_route and route['lane'] != self.initial_route['lane']:
                target = self.initial_route['lane']
                for _ in range(10):
                    panel = self.get_panel()
                    cur = panel['route']
                    proof = http_call(self.base, 'POST', '/v1/proofs',
                                      body=dict(at=panel['rollup_water']), timeout=8)
                    if proof['code'] == 201 and proof['packet'].get('passed'):
                        r = http_call(self.base, 'POST', '/v1/route',
                                      body=dict(lane=target, epoch=cur['epoch'],
                                                certificate=proof['packet']['id']), timeout=8)
                        if r['code'] == 200:
                            break
                    sleep(0.08)
            panel = self.get_panel()
            info['route_after'] = {k: panel['route'].get(k) for k in
                                   ('lane', 'epoch', 'edition', 'query_delay_ms', 'max_lag', 'hold')}
        except Exception as exc:  # 恢复失败不应掩盖验收结论
            info['error'] = f'{type(exc).__name__}: {exc}'
        self.restore_info = info
        return info

    # -- 主流程 -------------------------------------------------------------

    def run(self):
        bundle = None
        writer_futures = []
        try:
            self.log_line(f'验收轮次开始 run={self.run_id} api={self.base} writers={self.writers} '
                          f'预算 {self.deadline.seconds:.0f}s')
            panel0 = self.get_panel()
            self.initial_route = dict(panel0['route'])
            self.generations['initial'] = dict(panel0['route'])
            self.log_line(f"入口初始路由 lane={panel0['route']['lane']} "
                          f"epoch={panel0['route']['epoch']} edition={panel0['route']['edition']}")

            # 配置 420ms 读延时，制造跨操作在途旧读；max_lag 放到上限以便切换重试。
            setup = self.post_settings(hold=False, max_lag=32,
                                       query_delay_ms=OLD_READ_DELAY_MS)
            self.generations['pre_forward'] = {k: setup.get(k) for k in
                                               ('lane', 'epoch', 'edition', 'query_delay_ms')}
            self.log_line(f'已设置读延时 {OLD_READ_DELAY_MS}ms，准备跨操作旧读')

            for worker in range(self.writers):
                writer_futures.append(self.wpool.submit(self.writer, worker))

            if not self.book.anchor_ready.wait(timeout=8):
                raise AcceptanceError('锚点样本 w0/c0 的四个里程碑回执在 8s 内未齐')
            anchor = dict(self.book.anchor)
            self.log_line(f"锚点里程碑回执: m59=seq{anchor.get('m59')} "
                          f"m60=seq{anchor.get('m60')} mneg=seq{anchor.get('mneg')} "
                          f"mwd=seq{anchor.get('mwd')}")
            sleep(0.6)  # 让八路流量与在途重叠积累

            # 一次跨操作旧读：不钉水位，由服务按接单时水位/读源/设定读完。
            old_future = self.submit_read(
                'old-cross', 'old_cross', '/v1/buckets', self.wparams,
                order=0, window=WINDOW_FORWARD,
                expected_generation=self.generations['pre_forward'])
            sleep(0.15)

            post_forward = self.run_window_phase(
                WINDOW_FORWARD, lambda: self.handoff(WINDOW_FORWARD))
            self.generations['post_forward'] = {k: post_forward.get(k) for k in
                                                ('lane', 'epoch', 'edition', 'query_delay_ms')}

            # 四个中途固定水位读（显式 lane=journal 钉原始账，水位必已签收）。
            mid_futures = []
            for order, role, rid in ((1, 'm59', 'mid-1'), (2, 'm60', 'mid-2'),
                                     (3, 'mneg', 'mid-3'), (4, 'mwd', 'mid-4')):
                water = anchor[role]
                mid_futures.append(self.submit_read(
                    rid, 'pinned_mid', '/v1/inspect',
                    dict(self.wparams, lane='journal', at=water),
                    order=order, window=WINDOW_FORWARD if order <= 2 else WINDOW_RELOAD))
            # W1 同窗口新读：走当前路由（正切后应为新读源/新代次），钉在迁桶水位。
            w1_future = self.submit_read(
                'w1-new', 'window_new', '/v1/buckets',
                dict(self.wparams, at=anchor['m60']), order=5,
                window=WINDOW_FORWARD,
                expected_generation=self.generations['post_forward'], retry_425=6.0)

            post_reload = self.run_window_phase(
                WINDOW_RELOAD, self.reload_control)
            self.generations['post_reload'] = {k: post_reload.get(k) for k in
                                               ('lane', 'epoch', 'edition', 'query_delay_ms')}

            # 收集旧读与 W1 批次（它们的证据计时在请求线程内已固定）。
            old_future.result(timeout=12)
            for future in mid_futures:
                future.result(timeout=12)
            w1_future.result(timeout=12)
            self.log_line('跨操作旧读与 4 个中途水位读、W1 新读均已取回')

            # W2 同窗口新读：热重载后的当前设定（延时 0、新 edition）。
            w2 = self.capture_read(
                'w2-new', 'window_new', '/v1/buckets',
                dict(self.wparams, at=anchor['mwd']), order=6, window=WINDOW_RELOAD,
                expected_generation=self.generations['post_reload'], retry_425=6.0)
            self.log_line(f"W2 新读 water={w2['declared']['water']} "
                          f"lane={w2['declared']['lane']} edition={w2['declared']['edition']}")

            sleep(0.45)
            post_rollback = self.run_window_phase(
                WINDOW_ROLLBACK, lambda: self.handoff(WINDOW_ROLLBACK))
            self.generations['post_rollback'] = {k: post_rollback.get(k) for k in
                                                 ('lane', 'epoch', 'edition', 'query_delay_ms')}

            # W3 同窗口新读：回切后走回启动读源，水位取当前已见最大回执线。
            late_water = self.book.max_seq()
            self.capture_read(
                'w3-new', 'window_new', '/v1/buckets',
                dict(self.wparams, at=late_water), order=7, window=WINDOW_ROLLBACK,
                expected_generation=self.generations['post_rollback'])

            sleep(0.30)
            self.stop.set()
            writer_rows = []
            for future in writer_futures:
                writer_rows.extend(future.result(timeout=20))
            self.wpool.shutdown(wait=True)

            self.log_line(f'写入结束：客户端记录 {len(writer_rows)} 行，拉取回执链核对')
            receipts, pages = self.fetch_receipts(self.prefix)
            observed_seqs = {r['seq'] for r in writer_rows if r.get('seq')}
            history_seqs = {r['seq'] for r in receipts}
            missing = sorted(history_seqs - observed_seqs)
            extra = sorted(observed_seqs - history_seqs)
            if missing or extra:
                raise AcceptanceError(
                    f'回执链与客户端记录不一致: history={len(history_seqs)} '
                    f'observed={len(observed_seqs)} missing={missing[:10]} extra={extra[:10]}')
            max_water = max(history_seqs)
            self.log_line(f'回执链一致：{len(receipts)} 条本前缀回执，分页 {pages}，收尾水位 seq={max_water}')

            self.catchup(max_water)
            self.capture_read('tail-journal', 'final_tail', '/v1/inspect',
                              dict(self.wparams, lane='journal', at=max_water), order=8)
            self.capture_read('tail-rollup', 'final_tail', '/v1/inspect',
                              dict(self.wparams, lane='rollup', at=max_water), order=9,
                              retry_425=8.0)

            reads = [self.reads[key] for key in sorted(
                self.reads, key=lambda rid: self.reads[rid]['order'])]
            bundle = dict(
                schema=SCHEMA, mode='live', run_id=self.run_id, api_base=self.base,
                writers=self.writers,
                started_at=_iso_wall(self.wall0),
                duration_seconds=self.rel(monotonic()),
                budget_seconds=self.deadline.seconds,
                clock='seconds_since_run_start',
                prefix=self.prefix, area=self.wparams['area'],
                window=dict(start=self.wparams['start'], end=self.wparams['end']),
                windows=self.windows, generations=self.generations,
                anchor=anchor, receipts=receipts, write_rows=writer_rows, reads=reads,
                chain_check=dict(observed=len(observed_seqs), history=len(history_seqs),
                                 missing=missing, extra=extra, pages=pages,
                                 max_water=max_water),
                rollup_caught_up=True)
            self.log_line(f'验收证据打包完成，用时 {bundle["duration_seconds"]:.2f}s')
            return bundle
        finally:
            self.stop.set()
            try:
                self.wpool.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass
            try:
                self.io_pool.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass
            info = self.restore_online_entry()
            if bundle is not None:
                bundle['restore'] = info
                bundle['duration_seconds'] = self.rel(monotonic())
            self.log_line(f'线上入口恢复: {info.get("route_after") or info}')


def run_live(api_base=None, writers=DEFAULT_WRITERS, max_seconds=DEFAULT_BUDGET_SECONDS,
             log=print):
    api_base = api_base or os.environ.get('MF_API') or 'http://api:8080'
    runner = LiveRunner(api_base, writers=writers, max_seconds=max_seconds, log=log)
    return runner.run()
