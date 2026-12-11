"""分块续核演练：冻结水位、热重载接班与恢复语义。

演练一（主演练）：
  1. 生成至少 600 个非空桶并冻结一个核验水位；
  2. 分块推进核验，中途在八路并发写入下执行两次热重载，并修改已经核过的样本；
  3. 重启 API（接班）后续核，直至整份通过；
  4. 用该水位的一次完整核验对照覆盖范围、两侧桶结果与回执身份；
  5. 记录每次推进/续核请求延迟，断言 P95 不超过 300ms；
  6. 通过凭据执行接管读流量，并验证未通过凭据无法接管。

演练二（目标欠账）：
  1. 暂缓滚算后建立一个目标尚未追平的核验；
  2. 重启 API，确认仍能从有效进度接下去；
  3. 解除暂缓追平后完成核验。
"""
import argparse
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4

API = 'http://127.0.0.1:8080'
START = 1_767_225_600
WINDOW_END = START + 86400
LATENCY_LIMIT_MS = 300.0


class Client:
    def __init__(self):
        self.latencies = []
        self.verification_latencies = []

    def call(self, path, body=None, expect=None, **params):
        if params:
            path += '?' + urllib.parse.urlencode(params)
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(API + path, data=data,
                                         headers={'Content-Type': 'application/json'})
        begin = time.monotonic()
        try:
            response = urllib.request.urlopen(request, timeout=10)
            code = response.code
            packet = json.loads(response.read())
        except urllib.error.HTTPError as exc:
            code = exc.code
            packet = json.loads(exc.read())
        elapsed = (time.monotonic() - begin) * 1000
        record = dict(path=path, code=code, ms=round(elapsed, 3))
        self.latencies.append(record)
        if '/v1/verifications' in path:
            self.verification_latencies.append(record)
        if expect is not None and code != expect:
            raise AssertionError(f'{path} expected {expect}, got {code}: {packet}')
        return code, packet

    def p95(self, records=None):
        values = sorted(item['ms'] for item in (records or self.latencies))
        idx = max(0, int(round(0.95 * len(values))) - 1)
        return values[idx]


def wait_panel(client, predicate, timeout=30):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        _, last = client.call('/v1/panel')
        if predicate(last):
            return last
        time.sleep(0.05)
    raise AssertionError(f'panel condition timeout: {last}')


def wait_rollup(client, water, timeout=30):
    return wait_panel(client, lambda p: p['rollup_water'] >= water, timeout)


def seed_buckets(client, target_buckets):
    """每个样本落在独立分钟，制造目标数量的非空桶。"""
    prefix = 'drill-' + uuid4().hex[:10]
    seq = 0
    receipts = []
    for index in range(target_buckets):
        body = dict(sample=f'{prefix}-s{index}', token=f'{prefix}-t{index}', expect=0,
                    area=f'{prefix}-area', second=START + index * 60,
                    units=(index % 17) - 8)
        code, packet = client.call('/v1/revisions', body, expect=201)
        seq = packet['seq']
        receipts.append(packet)
    return prefix, seq, receipts


def drive_until(client, run_id, batch, stop_after=None, allow_pending=False):
    """推进核验，返回每一轮结果；stop_after 给定时在累计核满指定桶数后停下。"""
    rounds = []
    while True:
        code, packet = client.call('/v1/verifications', {'run': run_id, 'batch': batch})
        if code == 425 and allow_pending:
            rounds.append(dict(status='pending', packet=packet))
            return rounds, None
        assert code == 201, packet
        rounds.append(packet)
        if packet['status'] != 'running':
            return rounds, packet
        if stop_after is not None and packet['progress']['checked'] >= stop_after:
            return rounds, packet


def restart_api():
    import os
    import signal
    pid = int(open('/tmp/mf-runtime/run/api.pid').read())
    os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            urllib.request.urlopen(API + '/health', timeout=1)
            time.sleep(0.1)
        except Exception:
            break
    os.system('bash /tmp/mf-runtime/bin/apps.sh >/dev/null 2>&1')
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            urllib.request.urlopen(API + '/health', timeout=1)
            return
        except Exception:
            time.sleep(0.2)
    raise AssertionError('api did not come back after restart')


def writer_worker(prefix, worker, stop, client):
    made = []
    index = 0
    while not stop.is_set():
        name = f'{prefix}-w{worker}-{index}'
        body = dict(sample=name, token=f'{name}.0', expect=0, area=f'{prefix}-load',
                    second=START + 6000 + worker * 60 + index, units=(index % 9) - 4)
        code, packet = client.call('/v1/revisions', body)
        if code == 201:
            made.append(packet['seq'])
        index += 1
        time.sleep(0.012)
    return made


def hot_reload(client, edition, **changes):
    code, packet = client.call('/v1/reload', {'edition': edition, **changes}, expect=200)
    return packet


def main_drill(client, args):
    report = dict(name='resumable-full-bucket')
    panel = wait_panel(client, lambda p: p['source_water'] >= 0)
    before_water = panel['source_water']

    prefix, frozen, seed_receipts = seed_buckets(client, args.buckets)
    wait_rollup(client, frozen)
    panel = wait_panel(client, lambda p: p['source_water'] >= frozen)
    report['frozen_water'] = frozen
    report['seed_buckets'] = args.buckets

    # 冻结水位的一次完整核验（参照基线，不分块）
    code, reference = client.call('/v1/proofs', {'at': frozen}, expect=201)
    assert reference['passed'] and reference['source_count'] >= args.buckets, reference
    report['reference'] = {key: reference[key] for key in
                           ('status', 'source_count', 'rollup_count', 'source_buckets',
                            'rollup_buckets', 'source_receipts', 'rollup_receipts')}

    # 分块核验，先推进一部分后暂停（模拟交班点）
    batch = args.batch
    code, run = client.call('/v1/verifications', {'at': frozen, 'batch': batch}, expect=201)
    run_id = run['id']
    assert run['status'] == 'running' and run['water'] == frozen
    first_phase, run = drive_until(client, run_id, batch, stop_after=args.partial)
    checkpoint = run['progress'].copy()
    report['checkpoint_after_partial'] = checkpoint
    assert 0 < checkpoint['checked'] < run['progress']['total'], checkpoint

    # 八路并发写入 + 两次热重载 + 修改已核过的样本
    panel = wait_panel(client, lambda p: p['source_water'] >= frozen)
    edition = panel['route']['edition']
    stop = Event()
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(writer_worker, prefix, w, stop, client) for w in range(8)]
        time.sleep(0.4)
        edition = hot_reload(client, edition, query_delay_ms=40)['edition']
        time.sleep(0.3)
        # 修改一个已经核过的样本（新修订在冻结水位之后，不影响冻结视图）
        edited = f'{prefix}-s0'
        code, edit1 = client.call('/v1/revisions', dict(
            sample=edited, token=f'{prefix}-t0.r1', expect=1, area=f'{prefix}-area',
            second=START + 60, units=77), expect=201)
        time.sleep(0.3)
        edition = hot_reload(client, edition, max_lag=16, query_delay_ms=0)['edition']
        time.sleep(0.4)
        # 再次修改同一个已核样本（撤回后重新登记），验证多版修订不污染冻结水位
        code, edit2 = client.call('/v1/revisions', dict(
            sample=edited, token=f'{prefix}-t0.r2', expect=2, area=f'{prefix}-area',
            second=START + 120, units=None), expect=201)
        code, edit3 = client.call('/v1/revisions', dict(
            sample=edited, token=f'{prefix}-t0.r3', expect=3, area=f'{prefix}-area',
            second=START + 180, units=-21), expect=201)
        stop.set()
        written = sorted(seq for future in futures for seq in future.result())
    report['concurrent_writes'] = len(written)
    report['edited_sample_revisions'] = [edit1['seq'], edit2['seq'], edit3['seq']]
    new_water = wait_panel(client, lambda p: p['source_water'] >= max(written + [edit3['seq']]))['source_water']
    wait_rollup(client, new_water)
    assert new_water > frozen

    # 续核前进度必须原封不动（同一冻结水位、同一进度点）
    code, before_resume = client.call('/v1/verifications', run=run_id, expect=200)
    assert before_resume['progress'] == checkpoint, (before_resume['progress'], checkpoint)
    assert before_resume['water'] == frozen and before_resume['status'] == 'running'
    report['progress_survived_reloads'] = before_resume['progress']

    # 接班：重启 API 进程后从持久化进度续核
    restart_api()
    code, after_restart = client.call('/v1/verifications', run=run_id, expect=200)
    assert after_restart['progress'] == checkpoint, '重启后进度丢失'
    report['progress_survived_restart'] = after_restart['progress']

    rounds, finished = drive_until(client, run_id, batch)
    assert finished['status'] == 'passed', finished
    report['finished'] = {key: finished[key] for key in
                          ('id', 'status', 'water', 'certificate_id', 'source_receipts',
                           'rollup_receipts', 'source_buckets', 'rollup_buckets')}
    report['finished_progress'] = finished['progress']

    # 与同一冻结水位的一次完整核验对照
    code, second_full = client.call('/v1/proofs', {'at': frozen}, expect=201)
    assert second_full['passed']
    for key in ('source_buckets', 'rollup_buckets', 'source_receipts', 'rollup_receipts'):
        assert report['finished'][key] == second_full[key], key
    assert finished['progress']['checked'] == finished['progress']['total']
    assert finished['progress']['total'] == second_full['source_count'] == reference['source_count']
    report['full_proof'] = {key: second_full[key] for key in
                            ('source_count', 'rollup_count', 'source_buckets', 'rollup_buckets',
                             'source_receipts', 'rollup_receipts')}

    # 冻结水位的两侧桶快照逐桶相等（经由 inspect 独立取数）
    code, left = client.call('/v1/inspect', lane='journal', at=frozen,
                             start=START, end=WINDOW_END, expect=200)
    code, right = client.call('/v1/inspect', lane='rollup', at=frozen,
                              start=START, end=WINDOW_END, expect=200)
    assert left['buckets'] == right['buckets']
    drill_rows = [row for row in left['buckets'] if row['area'] == f'{prefix}-area']
    assert len(drill_rows) >= args.buckets
    report['bucket_rows_equal'] = True
    report['bucket_rows'] = len(left['buckets'])

    # 接管读流量：只有整份通过且满足当前切流条件（同代次、未超落后门槛）的凭据可用
    panel = wait_panel(client, lambda p: p['source_water'] >= new_water)
    epoch = panel['route']['epoch']
    target = 'rollup' if panel['route']['lane'] == 'journal' else 'journal'
    # 冻结水位凭据此刻已落后当前写入，必须被切流门槛拒绝
    code, stale = client.call('/v1/route', dict(lane=target, epoch=epoch,
                                                certificate=finished['certificate_id']))
    assert code == 409 and stale['code'] == 'certificate_too_old', stale
    report['stale_certificate_rejected'] = stale
    code, current_proof = client.call('/v1/proofs', {}, expect=201)
    assert current_proof['passed']
    code, switched = client.call('/v1/route', dict(lane=target, epoch=epoch,
                                                   certificate=current_proof['id']), expect=200)
    assert switched['lane'] == target and switched['epoch'] == epoch + 1
    report['route_after_takeover'] = switched
    # 切回，恢复演练前读源：反向切换需要新一代次的新凭据
    code, back_proof = client.call('/v1/proofs', {}, expect=201)
    assert back_proof['passed'] and back_proof['epoch'] == switched['epoch']
    code, back = client.call('/v1/route', dict(
        lane='journal' if target == 'rollup' else 'rollup',
        epoch=switched['epoch'], certificate=back_proof['id']), expect=200)
    report['route_restored'] = back['lane']

    verify_p95 = client.p95(client.verification_latencies)
    report['verification_request_p95_ms'] = verify_p95
    report['verification_request_count'] = len(client.verification_latencies)
    assert verify_p95 <= LATENCY_LIMIT_MS, verify_p95
    return report


def lagging_drill(client, args):
    report = dict(name='target-not-caught-up')
    panel = wait_panel(client, lambda p: True)
    edition = panel['route']['edition']
    # 暂缓滚算，制造目标尚未追平
    edition = hot_reload(client, edition, hold=True)['edition']
    prefix = 'lag-' + uuid4().hex[:10]
    last_seq = 0
    for index in range(40):
        body = dict(sample=f'{prefix}-s{index}', token=f'{prefix}-t{index}', expect=0,
                    area=f'{prefix}-area', second=START + 9000 + index * 60, units=index - 20)
        code, packet = client.call('/v1/revisions', body, expect=201)
        last_seq = packet['seq']
    target = last_seq
    # 建立核验并推进：滚算欠账时必须 425 pending，进度保持有效
    code, run = client.call('/v1/verifications', {'at': target, 'batch': 16})
    assert code == 425 and run['code'] == 'water_pending', run
    code, view = client.call('/v1/verifications', expect=200)
    assert view['status'] == 'running' and view['water'] == target and view['progress']['checked'] == 0
    run_id = view['id']
    report['pending_run'] = dict(id=run_id, water=target, checked=0)

    # 接班：重启 API，恢复后仍能从同一有效进度接下去
    restart_api()
    code, after_restart = client.call('/v1/verifications', run=run_id, expect=200)
    assert after_restart['status'] == 'running' and after_restart['water'] == target
    report['recovered_after_restart'] = after_restart['progress']
    # 仍欠账时续核依旧 425
    code, again = client.call('/v1/verifications', {'run': run_id, 'batch': 16})
    assert code == 425 and again['code'] == 'water_pending', again
    report['still_pending_after_restart'] = True

    # 解除暂缓、追平后从同一 run 续核到通过
    panel = wait_panel(client, lambda p: True)
    hot_reload(client, panel['route']['edition'], hold=False)
    wait_rollup(client, target)
    rounds, finished = drive_until(client, run_id, 16)
    assert finished['status'] == 'passed' and finished['water'] == target, finished
    report['completed_run'] = dict(id=run_id, status=finished['status'],
                                   progress=finished['progress'],
                                   certificate_id=finished['certificate_id'])
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--buckets', type=int, default=640)
    parser.add_argument('--batch', type=int, default=128)
    parser.add_argument('--partial', type=int, default=210)
    parser.add_argument('--out', type=str)
    args = parser.parse_args()
    client = Client()
    results = dict(drills=[main_drill(client, args), lagging_drill(client, args)],
                   verification_request_p95_ms=client.p95(client.verification_latencies),
                   verification_request_count=len(client.verification_latencies),
                   overall_request_p95_ms=client.p95(),
                   overall_request_count=len(client.latencies),
                   latency_limit_ms=LATENCY_LIMIT_MS)
    text = json.dumps(results, ensure_ascii=False, indent=2)
    if args.out:
        open(args.out, 'w', encoding='utf-8').write(text)
    print(text)


if __name__ == '__main__':
    main()
