"""现场排查演练：区分「已正确应用的业务扣减」与「已经发出但未应用的修订」。

容器内用法（与 README 其它演练入口一致）::

    docker compose run --rm -T --no-deps \
        -v "$PWD/evidence:/evidence" load \
        python -m exercise.triage --writers 8 --out /evidence/triage.json

或在宿主机用包装脚本（推荐，含重启窗口）::

    ./exercise/triage.sh           # 三段现场
    ./exercise/triage.sh --restart # 应用落后窗口内重启 publisher+calculator

可选地让演练在「应用落后」阶段触发一次重启，证明重启不会替应用线补课::

    docker compose run --rm -T --no-deps \
        -v "$PWD/evidence:/evidence" load \
        python -m exercise.triage --writers 8 \
        --restart-cmd 'docker compose restart calculator' --out /evidence/triage.json

或把重启交给宿主机执行（`--restart-gate` 写文件，`exercise/restart-gate.sh`
在宿主机读到后重启并回执），这样负载容器里不需要 Docker 套接字。

本模块只经由项目入口（POST /v1/revisions、GET /v1/inspect、POST /v1/proofs、
POST /v1/route、POST /v1/reload、GET /v1/panel）取证，并直接读取两条持久化侧
（原始账、滚算账）与 Redis Stream 的原始行，不修改 fold 的任何运行逻辑。

一次演练包含三段现场，八路写入从头到尾不停：

``control``   只含合法扣减：负值更正、跨分钟迁移、撤回，全部被正常应用。
``lag``       先暂缓应用，再提交同样的负值更正与跨分钟迁移；发放线追平，应用线落后。
``recovery``  放开暂缓，等滚算追平且欠账回到凭据允许范围内，重新核验并回到切流流程。

除三段现场外，背景采样线程在整条时间线上连续记录两侧水位，用来证明恢复是
「滚算追平」而不是「重启」造成的，并给出自然欠账的上界。

每个现场都记录「触发 → 证据取齐」的实际耗时，要求不超过 15 秒。
"""

import argparse
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from threading import Event, Thread
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row

from exercise.client import START
from exercise.pattern import input_for, sample
from exercise.witness import p99, windows
from fold.shared import STREAM, message_bus

ROOT = os.getenv('MF_API', 'http://api:8080')
BUDGET_S = 15.0
SPAN_MINUTES = 2  # 秒 59 与秒 60 所在的相邻两个分钟桶


def utcnow():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')


def http_json(path, body=None, **params):
    if params:
        path += '?' + urlencode(params)
    packet = Request(ROOT + path, data=None if body is None else json.dumps(body).encode(),
                     headers={'Content-Type': 'application/json'})
    try:
        response = urlopen(packet, timeout=5)
    except HTTPError as exc:
        response = exc
    with response:
        return response.code, json.load(response)


class Recorder:
    """保存每一次现场调用的状态码、起止时刻和原始返回。"""

    def __init__(self):
        self.calls = []

    def http(self, label, path, body=None, expect=None, **params):
        record = dict(label=label, path=path, started=utcnow())
        if body is not None:
            record['body'] = body
        if params:
            record['params'] = params
        start = monotonic()
        status, packet = http_json(path, body, **params)
        record.update(status=status, ended=utcnow(),
                      elapsed_ms=round((monotonic() - start) * 1000, 3), result=packet)
        self.calls.append(record)
        if expect is not None and status != expect:
            raise RuntimeError(f'{label}: expected {expect}, got {status}: {packet}')
        return packet

    def panel(self, label='panel'):
        return self.http(label, '/v1/panel', expect=200)


def wait_until(read, ready, timeout=BUDGET_S, interval=.035):
    start = monotonic()
    state = read()
    while not ready(state):
        if monotonic() - start >= timeout:
            return state, monotonic() - start, False
        sleep(interval)
        state = read()
    return state, monotonic() - start, True


def journal_rows(samples):
    with psycopg.connect(os.environ['MF_JOURNAL'], row_factory=dict_row, connect_timeout=2) as db:
        return dict(at=utcnow(),
                    write_clock=db.execute('SELECT water FROM write_clock').fetchone(),
                    emitted=db.execute('SELECT water FROM emitted').fetchone(),
                    settings=db.execute('SELECT lane, epoch, edition, query_delay_ms, hold, max_lag '
                                        'FROM settings').fetchone(),
                    revisions=db.execute('''SELECT seq, sample, rev, area, second, units, token, digest
                                             FROM revisions WHERE sample = ANY(%s) ORDER BY seq''',
                                         (list(samples),)).fetchall())


def rollup_rows(seqs, areas):
    with psycopg.connect(os.environ['MF_ROLLUP'], row_factory=dict_row, connect_timeout=2) as db:
        return dict(at=utcnow(),
                    applied_cursor=db.execute('SELECT water, redis_id, duplicates '
                                              'FROM applied_cursor').fetchone(),
                    application_max=db.execute('SELECT max(seq) AS seq FROM application').fetchone(),
                    applied_case=db.execute('SELECT seq, token FROM application WHERE seq = ANY(%s) '
                                            'ORDER BY seq', (list(seqs),)).fetchall(),
                    bucket_steps=db.execute('''SELECT area, minute, seq, n, total FROM bucket_step
                                                WHERE area = ANY(%s) ORDER BY area, minute, seq''',
                                            (list(areas),)).fetchall())


def bus_rows(seqs, scan=6000):
    """从流尾反查最近条目：流会持续增长，不能只扫头部。"""
    bus = message_bus()
    found = {}
    cursor = '+'
    scanned = 0
    while len(found) < len(seqs) and scanned < scan:
        batch = bus.xrevrange(STREAM, max=cursor, min='-', count=min(500, scan - scanned))
        if not batch:
            break
        for entry_id, fields in batch:
            scanned += 1
            event = json.loads(fields['event'])
            if event['seq'] in seqs:
                found[event['seq']] = dict(stream_id=entry_id, digest=event['digest'])
        cursor = '(' + batch[-1][0]
    return dict(at=utcnow(), scanned=scanned, depth_scan_limit=scan, found=found)


def fresh_process():
    """从新进程读同一组库，等于「重启后再看一次」会看到的状态。"""
    code = (
        "import json,os,psycopg\n"
        "from psycopg.rows import dict_row\n"
        "j=psycopg.connect(os.environ['MF_JOURNAL'],row_factory=dict_row)\n"
        "r=psycopg.connect(os.environ['MF_ROLLUP'],row_factory=dict_row)\n"
        "s=j.execute('SELECT lane,epoch,edition,hold FROM settings').fetchone()\n"
        "print(json.dumps({'hold':s['hold'],'lane':s['lane'],'epoch':s['epoch'],"
        "'edition':s['edition'],"
        "'source':j.execute('SELECT water FROM write_clock').fetchone()['water'],"
        "'emitted':j.execute('SELECT water FROM emitted').fetchone()['water'],"
        "'applied':r.execute('SELECT water FROM applied_cursor').fetchone()['water']}))\n"
    )
    started = utcnow()
    begin = monotonic()
    proc = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True,
                          timeout=20, env=os.environ.copy())
    return dict(started=started, ended=utcnow(),
                elapsed_ms=round((monotonic() - begin) * 1000, 3),
                returncode=proc.returncode, stdout=proc.stdout.strip(), stderr=proc.stderr.strip())


def dataset_volume():
    """统计两侧数据量：证明复跑前是否需要干净卷，避免把数据量误判为契约失败。"""
    with psycopg.connect(os.environ['MF_JOURNAL'], row_factory=dict_row, connect_timeout=2) as source, \
         psycopg.connect(os.environ['MF_ROLLUP'], row_factory=dict_row, connect_timeout=2) as replica:
        return dict(at=utcnow(),
                    journal_revisions=source.execute('SELECT count(*) AS n FROM revisions').fetchone()['n'],
                    rollup_steps=replica.execute('SELECT count(*) AS n FROM bucket_step').fetchone()['n'],
                    rollup_applied=replica.execute('SELECT water FROM applied_cursor').fetchone()['water'])


def restart_command(command):
    started = utcnow()
    begin = monotonic()
    proc = subprocess.run(command, shell=True, capture_output=True, text=True, timeout=120)
    return dict(command=command, started=started, ended=utcnow(),
                elapsed_ms=round((monotonic() - begin) * 1000, 3),
                returncode=proc.returncode, stdout=proc.stdout.strip(), stderr=proc.stderr.strip())


def restart_via_gate(directory, tag, before, wait=40.0):
    """写 gate 文件并等外部 ack：用于让宿主机的 docker compose 在窗口内重启。"""
    folder = Path(directory)
    folder.mkdir(parents=True, exist_ok=True)
    gate = folder / 'restart-gate.json'
    ack = folder / 'restart-ack.json'
    for stale in (gate, ack):
        if stale.exists():
            stale.unlink()
    gate.write_text(json.dumps(dict(tag=tag, requested_at=utcnow(), before=before),
                               ensure_ascii=False), encoding='utf-8')
    deadline = monotonic() + wait
    while monotonic() < deadline:
        if ack.exists():
            try:
                return json.loads(ack.read_text(encoding='utf-8'))
            except ValueError:
                sleep(.05)
                continue
        sleep(.05)
    return dict(tag=tag, ack_missing=True, waited_seconds=round(wait, 3),
                message='外部未在窗口内重启；本条不带重启证据')


def writer(prefix, worker, stop, records, failures):
    index = 0
    while not stop.is_set():
        body = input_for(prefix, worker, index)
        started = utcnow()
        begin = monotonic()
        try:
            status, receipt = http_json('/v1/revisions', body)
            if status != 201:
                raise RuntimeError(f'status {status}: {receipt}')
        except Exception as exc:  # 现场写入失败必须原样留证
            failures.append(dict(worker=worker, index=index, first=body['expect'] == 0,
                                 body=body, started=started, error=repr(exc)))
            sleep(.05)
            index += 1
            continue
        ended, finish = utcnow(), monotonic()
        records.append(dict(worker=worker, index=index, body=body, receipt=receipt,
                            start=begin, end=finish, started=started, ended=ended,
                            ms=round((finish - begin) * 1000, 3), first=body['expect'] == 0))
        if index % 13 == 0:
            try:
                status, replay = http_json('/v1/revisions', body)
                if status != 200 or replay.get('replay') is not True:
                    failures.append(dict(worker=worker, index=index, first=False, replay=True,
                                         body=body, started=utcnow(),
                                         error=f'replay mismatch {status}: {replay}'))
            except Exception as exc:
                failures.append(dict(worker=worker, index=index, first=False, replay=True,
                                     body=body, started=utcnow(), error=repr(exc)))
        index += 1
        sleep(.04)


def sample_panels(stop, samples, interval=.1):
    """背景采样：连续记录两侧水位，作为恢复时序的墙钟证据。"""
    while not stop.is_set():
        started = utcnow()
        try:
            status, packet = http_json('/v1/panel')
        except Exception as exc:
            samples.append(dict(at=started, error=repr(exc)))
        else:
            samples.append(dict(at=started, status=status,
                                source=packet.get('source_water'),
                                sent=packet.get('sent_water'),
                                applied=packet.get('rollup_water'),
                                lane=packet.get('route', {}).get('lane'),
                                hold=packet.get('route', {}).get('hold'),
                                duplicates=packet.get('duplicates')))
        sleep(interval)


def write(recorder, label, body):
    return recorder.http(label, '/v1/revisions', body, expect=201)


def view(recorder, label, lane, area, water, expect=200):
    """同一水位、指定读源、相邻两个分钟桶的快照。"""
    return recorder.http(label, '/v1/inspect', lane=lane, area=area, at=water, expect=expect,
                         start=START, end=START + SPAN_MINUTES * 60)


def proof(recorder, label, water, expect=201):
    return recorder.http(label, '/v1/proofs', {'at': water}, expect=expect)


def same_buckets(left, right):
    return left.get('buckets') == right.get('buckets')


def expected_buckets(area, revisions):
    """按样本最后一版复算区间内分钟桶，作为两侧比对的独立基准。"""
    latest = {}
    for row in sorted(revisions, key=lambda item: item['seq']):
        latest[row['sample']] = row
    counts = {}
    for row in latest.values():
        if row['units'] is None:
            continue
        key = (row['area'], row['second'] // 60 * 60)
        count, total = counts.get(key, (0, 0))
        counts[key] = (count + 1, total + row['units'])
    return [dict(area=key[0], minute=key[1], n=value[0], total=value[1])
            for key, value in sorted(counts.items()) if key[0] == area]


def routed_read(recorder, label, area):
    """走当前读路的默认查询（不传 at），复现「某分钟桶少了一笔」的现场表象。"""
    return recorder.http(label, '/v1/buckets', area=area, start=START,
                         end=START + SPAN_MINUTES * 60)


def safe_switch(recorder, label, target, attempts=40, max_lag=None):
    """按值班流程取当前代次的新凭据再换接；旧凭据过期时重取。

    返回体里保留每一次被拒的状态码，供值班记录和报告引用。"""
    tries = []
    for _ in range(attempts):
        state = recorder.panel(f'{label}:panel')
        if state['route']['lane'] == target:
            return dict(accepted=True, already=True, tries=tries, state=state)
        gap = state['source_water'] - state['rollup_water']
        if max_lag is not None and gap > max_lag:
            # 应用线还没进入凭据有效范围，先等滚算；这与「换接成功」是两回事。
            tries.append(dict(stage='wait_applied', gap=gap, max_lag=max_lag))
            sleep(.2)
            continue
        water = min(state['source_water'], state['rollup_water'])
        cert = proof(recorder, f'{label}:proof', water)
        if not cert['passed']:
            sleep(.05)
            continue
        began = len(recorder.calls)
        result = recorder.http(f'{label}:route', '/v1/route',
                               dict(lane=target, epoch=state['route']['epoch'],
                                    certificate=cert['id']))
        tries.append(dict(water=water, certificate=cert['id'],
                          status=recorder.calls[began]['status'], result=result))
        if result.get('lane') == target:
            return dict(accepted=True, already=False, tries=tries, state=result)
        sleep(.03)
    return dict(accepted=False, already=False, tries=tries, state=None)


class Scene:
    def __init__(self, name, area, samples):
        self.name = name
        self.area = area
        self.samples = samples

    def snapshot(self, recorder, water, rollup_ready, trigger_at, extra=None):
        began = monotonic()
        detail = dict(scene=self.name, triggered_at=utcnow(), water=water,
                      rollup_ready=rollup_ready)

        detail['panel'] = recorder.panel(f'{self.name}:panel')
        applied = detail['panel']['rollup_water']

        # 指定水位：原始账总能读；滚算账未到线时项目契约返回 425。
        detail['journal_at_water'] = view(recorder, f'{self.name}:journal@water',
                                          'journal', self.area, water)
        detail['rollup_at_water'] = view(recorder, f'{self.name}:rollup@water',
                                         'rollup', self.area, water,
                                         expect=200 if rollup_ready else 425)
        # 同一「滚算已应用水位」的两侧查询：这是判断差异是欠账还是分歧的分界。
        detail['journal_at_applied'] = view(recorder, f'{self.name}:journal@applied',
                                            'journal', self.area, applied)
        detail['rollup_at_applied'] = view(recorder, f'{self.name}:rollup@applied',
                                           'rollup', self.area, applied)
        # 走当前读路的默认查询：复现「某分钟桶少了一笔」的实际表象。
        detail['routed'] = routed_read(recorder, f'{self.name}:routed', self.area)
        detail['proof'] = proof(recorder, f'{self.name}:proof', water)

        detail['journal_rows'] = journal_rows(self.samples)
        detail['rollup_rows'] = rollup_rows(
            [row['seq'] for row in detail['journal_rows']['revisions']], [self.area])
        detail['bus'] = bus_rows({row['seq'] for row in detail['journal_rows']['revisions']})
        # 独立复算：以原始账最后一版为准，作为「这次应该是什么」的基准。
        detail['expected_buckets'] = expected_buckets(self.area,
                                                      detail['journal_rows']['revisions'])
        detail['journal_matches_expected'] = (detail['journal_at_water']['buckets']
                                              == detail['expected_buckets'])
        detail['rollup_matches_expected'] = (detail['rollup_at_water'].get('buckets')
                                             == detail['expected_buckets'])
        if extra:
            detail.update(extra)
        detail['snapshot_seconds'] = round(monotonic() - trigger_at, 3)
        detail['evidence_seconds'] = round(monotonic() - began, 3)
        detail['evidence_complete_at'] = utcnow()
        return detail


def signals(control, lag, recovery):
    """把三段现场的可比信号排成一张表。"""
    return {
        'control': dict(
            adjacent_buckets=control['journal_at_water']['buckets'],
            source_water=control['panel']['source_water'],
            sent_water=control['panel']['sent_water'],
            rollup_water=control['panel']['rollup_water'],
            journal_equals_rollup_at_water=same_buckets(control['journal_at_water'],
                                                        control['rollup_at_water']),
            proof_passed=control['proof']['passed'],
            proof_status=control['proof']['status'],
            rollup_at_water_code=200,
            routed_buckets=control['routed']['buckets'],
            case_in_application=[row['seq'] for row in control['rollup_rows']['applied_case']],
            case_in_stream=sorted(control['bus']['found']),
            cutover_accepted=control['switch']['accepted'],
        ),
        'lag': dict(
            adjacent_buckets=lag['journal_at_water']['buckets'],
            source_water=lag['panel']['source_water'],
            sent_water=lag['panel']['sent_water'],
            rollup_water=lag['panel']['rollup_water'],
            journal_equals_rollup_at_water=(None if lag['rollup_at_water'].get('code')
                                            else same_buckets(lag['journal_at_water'],
                                                              lag['rollup_at_water'])),
            journal_equals_rollup_at_applied=same_buckets(lag['journal_at_applied'],
                                                          lag['rollup_at_applied']),
            proof_passed=lag['proof']['passed'],
            proof_status=lag['proof']['status'],
            rollup_at_water_code=lag['rollup_at_water'].get('code', 200),
            rollup_reports_water=lag['rollup_at_water'].get('water'),
            routed_buckets=lag['routed']['buckets'],
            routed_missing_trigger_bucket=(lag['routed']['buckets']
                                           != lag['journal_at_water']['buckets']),
            case_in_application=[row['seq'] for row in lag['rollup_rows']['applied_case']],
            case_base_seqs=lag['base_seqs'],
            case_trigger_seqs=lag['trigger_seqs'],
            case_trigger_applied=[row['seq'] for row in lag['rollup_rows']['applied_case']
                                  if row['seq'] in set(lag['trigger_seqs'])],
            case_in_stream=sorted(lag['bus']['found']),
            cutover_code=lag['blocked_switch'].get('code'),
        ),
        'recovery': dict(
            adjacent_buckets=recovery['journal_at_water']['buckets'],
            source_water=recovery['panel']['source_water'],
            sent_water=recovery['panel']['sent_water'],
            rollup_water=recovery['panel']['rollup_water'],
            journal_equals_rollup_at_water=same_buckets(recovery['journal_at_water'],
                                                        recovery['rollup_at_water']),
            proof_passed=recovery['proof']['passed'],
            proof_status=recovery['proof']['status'],
            rollup_at_water_code=200,
            routed_buckets=recovery['routed']['buckets'],
            case_in_application=[row['seq'] for row in recovery['rollup_rows']['applied_case']],
            case_in_stream=sorted(recovery['bus']['found']),
            cutover_accepted=recovery['switch']['accepted'],
        ),
    }


def run(workers, restart=None, restart_gate=None):
    tag = uuid4().hex[:8]
    recorder = Recorder()
    prefix = 'live-' + tag
    failures = []
    records = []
    stop = Event()
    marks = {}
    out = dict(tag=tag, started=utcnow(), workers=workers, budget_seconds=BUDGET_S,
               span_minutes=SPAN_MINUTES)
    out['volume_before'] = dataset_volume()

    # 统一到 journal 读路、未暂缓、零读延时，避免上一次演练的持久设定干扰。
    state = recorder.panel('prepare:panel')
    if state['route']['lane'] != 'journal':
        out['prepare_switch'] = safe_switch(recorder, 'prepare:switch', 'journal')
        if not out['prepare_switch']['accepted']:
            raise RuntimeError('prepare: cannot return route to journal')
    recorder.http('prepare:settings', '/v1/reload',
                  {'edition': recorder.panel('prepare:edition')['route']['edition'],
                   'hold': False, 'max_lag': 32, 'query_delay_ms': 0}, expect=200)

    panel_samples = []
    sampler_stop = Event()
    sampler = Thread(target=sample_panels, args=(sampler_stop, panel_samples), daemon=True)
    sampler.start()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(writer, prefix, worker, stop, records, failures)
                   for worker in range(workers)]
        try:
            sleep(.5)  # 让八路写入先形成持续现场
            # ---------- control：只含合法扣减 ----------
            control = Scene('control', f'tri-{tag}-ctl',
                            [f'stay-{tag}-ctl', f'move-{tag}-ctl', f'gone-{tag}-ctl'])
            early = []
            for key, rev, offset, units in [
                (control.samples[0], 0, 59, 12), (control.samples[0], 1, 59, -3),
                (control.samples[1], 0, 59, 7), (control.samples[1], 1, 59, -2),
                (control.samples[2], 0, 59, 5),
            ]:
                early.append(write(recorder, f'control:write:{key}:{rev}',
                                   sample(key, rev, control.area, offset, units)))
            early_water = max(row['seq'] for row in early)
            wait_until(lambda: recorder.panel('control:wait-early'),
                       lambda p: p['rollup_water'] >= early_water, timeout=BUDGET_S)
            trigger_at = monotonic()
            late = [write(recorder, 'control:write:move:2',
                          sample(control.samples[1], 2, control.area, 60, -2)),
                    write(recorder, 'control:write:gone:1',
                          sample(control.samples[2], 1, control.area, 59, None))]
            water = max(row['seq'] for row in late)
            _state, wait_s, ready = wait_until(
                lambda: recorder.panel('control:wait-final'),
                lambda p: p['rollup_water'] >= water and p['sent_water'] >= water,
                timeout=BUDGET_S)
            control_detail = control.snapshot(
                recorder, water, ready, trigger_at,
                extra=dict(wait_seconds=round(wait_s, 3), catchup_ready=ready,
                           early_water=early_water, trigger_writes=late))
            control_detail['switch'] = safe_switch(recorder, 'control:cutover', 'rollup')
            control_detail['scene_seconds'] = round(monotonic() - trigger_at, 3)
            marks['control'] = (trigger_at, monotonic())
            if not ready:
                raise RuntimeError('control: rollup did not catch up within budget')

            # ---------- lag：已经发出、尚未应用 ----------
            lag = Scene('lag', f'tri-{tag}-lag',
                        [f'stay-{tag}-lag', f'move-{tag}-lag', f'gone-{tag}-lag'])
            base = [write(recorder, f'lag:write-base:{key}',
                          sample(key, 0, lag.area, 59, units))
                    for key, units in zip(lag.samples, (12, 7, 5))]
            base_water = max(row['seq'] for row in base)
            wait_until(lambda: recorder.panel('lag:wait-base'),
                       lambda p: p['rollup_water'] >= base_water, timeout=BUDGET_S)
            hold_state = recorder.http(
                'lag:hold', '/v1/reload',
                {'edition': recorder.panel('lag:edition')['route']['edition'], 'hold': True},
                expect=200)
            sleep(.25)  # 让暂缓前已取出的批次完成
            trigger_at = monotonic()
            pending = [write(recorder, 'lag:write:stay:1',
                             sample(lag.samples[0], 1, lag.area, 59, -3)),
                       write(recorder, 'lag:write:move:1',
                             sample(lag.samples[1], 1, lag.area, 59, -2)),
                       write(recorder, 'lag:write:move:2',
                             sample(lag.samples[1], 2, lag.area, 60, -2)),
                       write(recorder, 'lag:write:gone:1',
                             sample(lag.samples[2], 1, lag.area, 59, None))]
            water = max(row['seq'] for row in pending)
            _sent, send_s, sent_ready = wait_until(
                lambda: recorder.panel('lag:wait-sent'),
                lambda p: p['sent_water'] >= water, timeout=BUDGET_S)
            if not sent_ready:
                raise RuntimeError('lag: publisher did not reach the triggered revisions')
            pending_proof = proof(recorder, 'lag:proof-pending', water)
            pending_state = recorder.panel('lag:panel-pending')
            blocked = recorder.http('lag:cutover-blocked', '/v1/route',
                                    dict(lane='journal', epoch=pending_state['route']['epoch'],
                                         certificate=pending_proof['id']))
            restart_evidence = None
            if restart == '@gate' and restart_gate:
                before = recorder.panel('lag:restart-before')
                ack = restart_via_gate(restart_gate, tag, before)
                after = recorder.panel('lag:restart-after')
                restart_evidence = dict(
                    mode='external_gate', before=before, action=ack, after=after,
                    applied_changed=after['rollup_water'] - before['rollup_water'],
                    source_changed=after['source_water'] - before['source_water'],
                    hold_after=after['route']['hold'])
            elif restart:
                before = recorder.panel('lag:restart-before')
                action = restart_command(restart)
                sleep(.8)
                after = recorder.panel('lag:restart-after')
                restart_evidence = dict(
                    mode='local_command', before=before, action=action, after=after,
                    applied_changed=after['rollup_water'] - before['rollup_water'],
                    source_changed=after['source_water'] - before['source_water'],
                    hold_after=after['route']['hold'])
            lag_detail = lag.snapshot(
                recorder, water, False, trigger_at,
                extra=dict(wait_seconds=round(send_s, 3), publisher_ready=sent_ready,
                           hold_reload=hold_state, pending_proof=pending_proof,
                           blocked_switch=blocked, restart=restart_evidence,
                           trigger_writes=pending))
            lag_detail['scene_seconds'] = round(monotonic() - trigger_at, 3)
            lag_detail['trigger_seqs'] = [row['seq'] for row in pending]
            lag_detail['base_seqs'] = [row['seq'] for row in base]
            marks['lag'] = (trigger_at, monotonic())
            if blocked.get('code') != 'certificate_required':
                raise RuntimeError(f'lag: cutover should be blocked, got {blocked}')

            # ---------- recovery：放开暂缓，等滚算恢复 ----------
            trigger_at = monotonic()
            released = recorder.http(
                'recovery:hold-off', '/v1/reload',
                {'edition': recorder.panel('recovery:edition')['route']['edition'],
                 'hold': False}, expect=200)
            limit = recorder.panel('recovery:max-lag')['route']['max_lag']
            _healed, heal_s, healed_ready = wait_until(
                lambda: recorder.panel('recovery:wait'),
                lambda p: p['rollup_water'] >= water
                          and p['source_water'] - p['rollup_water'] <= limit,
                timeout=BUDGET_S)
            recovery_detail = lag.snapshot(
                recorder, water, True, trigger_at,
                extra=dict(wait_seconds=round(heal_s, 3), catchup_ready=healed_ready,
                           hold_reload=released))
            recovery_detail['switch'] = safe_switch(recorder, 'recovery:cutover', 'journal',
                                                    max_lag=recovery_detail['panel']['route']['max_lag'])
            recovery_detail['scene_seconds'] = round(monotonic() - trigger_at, 3)
            marks['recovery'] = (trigger_at, monotonic())
            sleep(.4)  # 换接后继续写入，证明三个窗口前后都有并发流量

            # ---------- 汇总结论 ----------
            spans = [dict(start=row['start'], end=row['end']) for row in records]
            out.update(
                finished=utcnow(),
                control=control_detail, lag=lag_detail, recovery=recovery_detail,
                signals=signals(control_detail, lag_detail, recovery_detail),
                write=dict(
                    configured_writers=workers,
                    active_writers=len({row['worker'] for row in records}),
                    acknowledged=len(records),
                    first_writes=sum(1 for row in records if row['first']),
                    first_write_errors=sum(1 for row in failures if row['first']),
                    failures=failures,
                    p99_ms=p99(records),
                    first_write_p99_ms=p99([row for row in records if row['first']]),
                    overlap=windows(spans, marks),
                    active_from=records[0]['started'],
                    active_to=records[-1]['ended'],
                    records=[dict(worker=row['worker'], index=row['index'], sample=row['body']['sample'],
                                  sample_rev=row['body']['expect'] + 1, seq=row['receipt']['seq'],
                                  started=row['started'], ended=row['ended'], ms=row['ms'],
                                  first=row['first']) for row in records],
                ),
            )
        finally:
            stop.set()
        for future in futures:
            future.result()
    sampler_stop.set()
    sampler.join(timeout=5)

    # 新进程视角放在八路写入停止之后：它要起解释器、加载 psycopg，
    # 放在写窗口内会抢占 CPU 并污染客户端 P99 的测量。
    out['fresh_process_after_write'] = fresh_process()
    out['volume'] = dataset_volume()
    out['timeline'] = dict(
        panel=sorted(panel_samples, key=lambda row: row['at']),
        calls=recorder.calls,
    )

    checks = {
        'eight_writers_configured': workers >= 8,
        'all_writers_active': out['write']['active_writers'] == workers,
        'first_write_errors_zero': out['write']['first_write_errors'] == 0,
        'write_p99_within_350ms': out['write']['p99_ms'] <= 350,
        'control_snapshot_within_budget': control_detail['snapshot_seconds'] <= BUDGET_S,
        'lag_snapshot_within_budget': lag_detail['snapshot_seconds'] <= BUDGET_S,
        'recovery_snapshot_within_budget': recovery_detail['snapshot_seconds'] <= BUDGET_S,
        'control_two_sides_equal': same_buckets(control_detail['journal_at_water'],
                                                control_detail['rollup_at_water']),
        'control_matches_expected': (control_detail['journal_matches_expected']
                                     and control_detail['rollup_matches_expected']),
        'control_proof_passed': control_detail['proof']['passed'] is True,
        'control_cutover_accepted': control_detail['switch']['accepted'] is True,
        'control_case_fully_applied': len(control_detail['rollup_rows']['applied_case']) == 7,
        'lag_publisher_reached_trigger': lag_detail['panel']['sent_water'] >= water,
        'lag_applied_behind': lag_detail['panel']['rollup_water'] < water,
        'lag_rollup_pending_at_water': lag_detail['rollup_at_water'].get('code') == 'water_pending',
        'lag_two_sides_equal_at_applied': same_buckets(lag_detail['journal_at_applied'],
                                                       lag_detail['rollup_at_applied']),
        'lag_proof_pending': lag_detail['proof']['passed'] is False
                             and lag_detail['proof']['status'] == 'pending',
        'lag_cutover_blocked': lag_detail['blocked_switch'].get('code') == 'certificate_required',
        'lag_case_not_applied': not [row for row in lag_detail['rollup_rows']['applied_case']
                                      if row['seq'] in set(lag_detail['trigger_seqs'])],
        'lag_base_already_applied': {row['seq'] for row in lag_detail['rollup_rows']['applied_case']}
                                    >= set(lag_detail['base_seqs']),
        'lag_case_emitted': len(lag_detail['bus']['found']) >= len(pending),
        'lag_routed_read_misses_bucket': lag_detail['routed']['buckets']
                                         != lag_detail['journal_at_water']['buckets'],
        'lag_journal_already_has_deduction': lag_detail['journal_matches_expected'],
        'lag_rollup_missing_at_water': (lag_detail['rollup_at_water'].get('code')
                                        == 'water_pending'
                                        and lag_detail['rollup_at_applied']['buckets']
                                        != lag_detail['expected_buckets']),
        'recovery_two_sides_equal': same_buckets(recovery_detail['journal_at_water'],
                                                 recovery_detail['rollup_at_water']),
        'recovery_matches_expected': (recovery_detail['journal_matches_expected']
                                      and recovery_detail['rollup_matches_expected']),
        'recovery_proof_passed': recovery_detail['proof']['passed'] is True,
        'recovery_case_applied': len(recovery_detail['rollup_rows']['applied_case']) == 7,
        'recovery_routed_read_complete': recovery_detail['routed']['buckets']
                                         == recovery_detail['journal_at_water']['buckets'],
        'recovery_cutover_accepted': recovery_detail['switch']['accepted'] is True,
    }
    if restart:
        checks['restart_does_not_drain'] = (restart_evidence['applied_changed'] == 0
                                            and restart_evidence['hold_after'] is True)
    out['checks'] = checks
    out['passed'] = all(checks.values())
    out['verdict'] = verdict(out)
    return out


def verdict(out):
    """把三段证据压成值班员可以直接照做的判断。"""
    control, lag, recovery = out['control'], out['lag'], out['recovery']
    if not out['checks']['lag_applied_behind']:
        meeting = 'no_backlog'
    elif (out['checks']['lag_journal_already_has_deduction']
          and out['checks']['lag_two_sides_equal_at_applied']):
        meeting = 'unapplied_revision'
    else:
        meeting = 'divergence'
    if out['checks']['recovery_two_sides_equal'] and out['checks']['recovery_proof_passed']:
        returning = 'ready_for_cutover'
    else:
        returning = 'keep_waiting'
    return dict(
        symptom='minute bucket short one entry' if out['checks']['lag_routed_read_misses_bucket']
                else 'no visible shortfall under this load',
        control_verdict='applied_business_deduction',
        lag_verdict=meeting,
        lag_reason={
            'unapplied_revision': '原始账已含负值更正，发放线已追平，应用线停在较早水位；'
                                  '同已应用水位的两侧查询一致，说明不是业务分歧。',
            'no_backlog': '应用线已经追平，本条不是欠账问题。',
            'divergence': '两侧在同一已应用水位上不一致，需要按业务分歧继续核对更正。',
        }[meeting],
        recovery_verdict=returning,
        resume_cutover=(returning == 'ready_for_cutover'),
        operator_checks=[
            'GET /v1/panel：比较 source_water、sent_water、rollup_water。'
            'sent 追平 source 而 rollup 落后，就是已发出未应用。',
            'GET /v1/inspect?lane=journal&at=<water> 与 lane=rollup&at=<water>：'
            '同一水位两侧桶必须一致；rollup 先返回 425 表示尚未到线。',
            'GET /v1/inspect?lane=journal&at=<rollup_water> 与 lane=rollup&at=<rollup_water>：'
            '在已应用水位上仍一致，说明差异只是欠账而不是数据分歧。',
            'POST /v1/proofs {"at": <water>}：passed=false 且 status=pending 表示候选未到线，'
            '不是对比失败。',
            'POST /v1/route：pending 凭据会被 409 certificate_required 拒绝，不要绕过。',
            '恢复后重取 proof，pending 变 match、两侧桶一致，再按正常切流流程换接。',
        ],
        recovery_evidence=dict(
            lag_gap=lag['panel']['source_water'] - lag['panel']['rollup_water'],
            recovery_gap=recovery['panel']['source_water'] - recovery['panel']['rollup_water'],
            recovery_wait_seconds=recovery.get('wait_seconds'),
            cutover_status=[item.get('status') for item in recovery['switch']['tries']],
        ),
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description='排查：业务扣减还是已发出未应用的修订')
    parser.add_argument('--writers', type=int, choices=range(2, 13), default=8)
    parser.add_argument('--out', type=Path, help='保存带时间的原始证据 JSON')
    parser.add_argument('--restart-cmd', help='可选：在应用落后阶段执行一次的重启命令')
    parser.add_argument('--restart-gate', type=Path,
                        help='可选：写 gate 文件等待宿主机重启（配合 exercise/restart-gate.sh）')
    args = parser.parse_args(argv)
    if args.restart_gate and not args.restart_cmd:
        args.restart_cmd = '@gate'
    result = run(args.writers, args.restart_cmd, args.restart_gate)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding='utf-8')
    summary = dict(passed=result['passed'], checks=result['checks'],
                   write={key: result['write'][key] for key in
                          ('configured_writers', 'active_writers', 'acknowledged',
                           'first_writes', 'first_write_errors', 'p99_ms',
                           'first_write_p99_ms', 'overlap')},
                   snapshot_seconds={name: result[name]['snapshot_seconds']
                                     for name in ('control', 'lag', 'recovery')},
                   verdict=result['verdict'],
                   signals=result['signals'])
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    sys.exit(main())
