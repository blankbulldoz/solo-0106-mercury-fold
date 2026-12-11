"""待水位长查询演练：24 个可重叠查询、6 ms 间隔、250 ms 等候预算。

场景在八路持续写入下进行：

* 先暂缓滚算并取冻结水位 W0，挑出随后 12 笔回执号码作为恢复批 A 的目标；
* 以 6 ms 间隔发出 24 个 ``wait_ms=250`` 的查询（前 12 个为恢复批 A，
  目标贴近 W0；后 12 个为超时批 B，目标远在暂停线之外）；
* 波次开始后短暂解除暂缓让 A 在预算内追到目标，随后重新暂缓，使 B 在
  整个等候窗口内始终面对暂停的滚算，全部以 425 + 观察水位结束；
* 波次期间热重载查询设置（delay=11），验证所有在途请求仍按接单快照返回；
* 另有已可读查询对照、调用方提前断开（经 panel 的等待计数确认服务端清理），
  以及横跨正切/回切与改设置的单请求钉选核验；
* 最后停写、追平、逐前缀复算两侧桶，并把读路/设置恢复到演练前状态。

指标门槛（与任务约定一致）：

* 超时批客户端发出→收到响应 P95（12 样本最近秩）<= 350 ms；
* 八路普通首写 P99 <= 350 ms；
* 恢复批全部 200 且桶内容与按回执复算一致；
* 断开请求在服务端登记为 canceled 且等待计数回落。

用法（独立负载容器）：
    docker compose run --rm -T --no-deps load python -m exercise.wait_drill
    docker compose run --rm -T --no-deps load python -m exercise.wait_drill \
        --writers 8 --interval-ms 6 --queries 24 --wait-ms 250 --trace /trace/wait.json
"""

import argparse
import json
import math
import socket
import sys
import threading
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from time import monotonic, sleep
from urllib.parse import urlsplit
from uuid import uuid4

from exercise.client import ROOT, START, call, edit, inspect, panel
from exercise.pattern import input_for
from exercise.witness import p99


def percentile(values, q):
    """Nearest-rank percentile (same convention as exercise.witness.p99)."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, min(len(ordered), math.ceil(q * len(ordered))))
    return round(ordered[rank - 1], 3)


def wait_until(target):
    while True:
        remaining = target - monotonic()
        if remaining <= 0:
            return
        sleep(min(remaining, 0.002) if remaining > 0.01 else remaining)


def http_get_timed(path, timeout=5.0):
    """One fresh HTTP connection; timer brackets send through full read."""
    parts = urlsplit(ROOT)
    host = parts.hostname or 'api'
    port = parts.port or (443 if parts.scheme == 'https' else 80)
    conn = HTTPConnection(host, port, timeout=timeout)
    started = monotonic()
    try:
        conn.request('GET', path, headers={'Connection': 'close'})
        response = conn.getresponse()
        raw = response.read()
        elapsed_ms = round((monotonic() - started) * 1000, 3)
        payload = json.loads(raw.decode('utf-8')) if raw else {}
        return response.status, payload, elapsed_ms
    finally:
        conn.close()


def switch_lane(target, attempts=24):
    """Proof at the current rollup line and switch, retrying lag races."""
    last = None
    for _ in range(attempts):
        current = panel()
        if current['route']['lane'] == target:
            return current['route']
        proof = call('/v1/proofs', {'at': current['rollup_water']}, code=201)
        if not proof.get('passed'):
            last = f"proof not passed at {current['rollup_water']}: {proof.get('status')}"
            sleep(0.05)
            continue
        try:
            return call('/v1/route', dict(lane=target, epoch=current['route']['epoch'],
                                          certificate=proof['id']))
        except RuntimeError as error:
            last = str(error)
            if 'certificate_too_old' not in last and 'certificate_required' not in last:
                raise
            sleep(0.05)
    raise RuntimeError(f'could not switch to {target}: {last}')


def ensure_lane(target):
    return switch_lane(target)


def edit_retry(**changes):
    """Reload settings, retrying the optimistic edition guard under races."""
    last = None
    for _ in range(12):
        try:
            return edit(**changes)
        except RuntimeError as error:
            last = error
            if 'edition_changed' not in str(error):
                raise
            sleep(0.02)
    raise RuntimeError(f'reload kept losing the edition race: {last}')


def wait_rollup_frozen(timeout=3.0, gap=0.08):
    """Return a rollup water that stays unchanged across two observations."""
    deadline = monotonic() + timeout
    previous = panel()['rollup_water']
    while monotonic() < deadline:
        sleep(gap)
        current = panel()['rollup_water']
        if current == previous:
            return current
        previous = current
    raise RuntimeError('rollup water never stabilized while hold was set')


def drill_writer(prefix, worker, stopped, confirmed, lock):
    i = 0
    while not stopped.is_set():
        body = input_for(prefix, worker, i)
        start = monotonic()
        receipt = call('/v1/revisions', body, code=201)
        end = monotonic()
        with lock:
            confirmed.append(dict(body=body, receipt=receipt, start=start, end=end))
        if i % 13 == 0:
            duplicate = call('/v1/revisions', body)
            assert duplicate == dict(receipt, replay=True)
        i += 1
        sleep(0.018)


def expected_prefix_buckets(confirmed, water, prefix):
    """Recompute prefix buckets at a receipt water from recorded revisions."""
    latest = {}
    for row in sorted(confirmed, key=lambda item: item['receipt']['seq']):
        seq = row['receipt']['seq']
        if seq <= water:
            latest[row['body']['sample']] = row['body']
    counts = defaultdict(lambda: [0, 0])
    for body in latest.values():
        if not body['sample'].startswith(prefix) or body['units'] is None:
            continue
        minute = body['second'] - body['second'] % 60
        bucket = counts[(body['area'], minute)]
        bucket[0] += 1
        bucket[1] += body['units']
    return [dict(area=area, minute=minute, n=n, total=total)
            for (area, minute), (n, total) in sorted(counts.items())]


def prefix_rows(buckets, prefix):
    return [dict(area=r['area'], minute=r['minute'], n=r['n'], total=r['total'])
            for r in buckets if r['area'].startswith(prefix)]


def disconnect_probe():
    """Open a long wait on a far target, close early, and watch cleanup."""
    before = panel()['waits']
    held = panel()
    target = held['rollup_water'] + 10_000
    parts = urlsplit(ROOT)
    host = parts.hostname or 'api'
    port = parts.port or 80
    query = (f'/v1/buckets?start={START}&end={START + 480}'
             f'&minimum={target}&wait_ms=3000')
    sock = socket.create_connection((host, port), timeout=3)
    try:
        request = (f'GET {query} HTTP/1.1\r\nHost: {host}:{port}\r\n'
                   'Connection: close\r\n\r\n')
        sock.sendall(request.encode('utf-8'))
        sleep(0.08)
        sock.close()
    finally:
        try:
            sock.close()
        except OSError:
            pass
    deadline = monotonic() + 3
    after = before
    while monotonic() < deadline:
        after = panel()['waits']
        if after['canceled'] > before['canceled'] and after['active'] == 0:
            break
        sleep(0.02)
    drained = after['canceled'] > before['canceled'] and after['active'] == 0
    return dict(target=target, canceled_before=before['canceled'],
                canceled_after=after['canceled'], active_after=after['active'],
                drained=drained)


def pinning_probe(prefix, confirmed):
    """One request spans switch forward/back and a settings reload."""
    edit(hold=False, query_delay_ms=0, max_lag=32)
    catch = panel()
    deadline = monotonic() + 8
    while catch['rollup_water'] < catch['source_water'] and monotonic() < deadline:
        sleep(0.03)
        catch = panel()
    pre = panel()
    epoch_pre = pre['route']['epoch']
    edition_pre = pre['route']['edition']
    lane_pre = pre['route']['lane']
    target_water = pre['rollup_water'] + 600

    box = {}

    def waiter():
        path = (f'/v1/buckets?start={START}&end={START + 480}'
                f'&at={target_water}&wait_ms=8000')
        status, payload, elapsed = http_get_timed(path, timeout=10)
        box['status'] = status
        box['payload'] = payload
        box['elapsed_ms'] = elapsed

    thread = threading.Thread(target=waiter, daemon=True)
    thread.start()
    # Wait until the request is genuinely registered as a waiting query.
    registered = False
    reg_deadline = monotonic() + 2
    while monotonic() < reg_deadline:
        waits = panel()['waits']
        if any(item['required'] == target_water and item['lane'] == lane_pre
               for item in waits['active_detail']):
            registered = True
            break
        sleep(0.01)
    # Settings change mid-wait: the pinned request must keep edition/delay 0.
    edit(query_delay_ms=11, hold=False, max_lag=32)
    # Forward switch rollup -> journal, then switch back to rollup.
    other = 'journal' if lane_pre == 'rollup' else 'rollup'
    out_forward = switch_lane(other)
    out_back = switch_lane(lane_pre)
    thread.join(timeout=10)
    if thread.is_alive():
        raise RuntimeError('pinned wait request never returned')
    current = panel()['route']
    reference = inspect(lane_pre, at=target_water)
    payload = box['payload']
    exact = payload.get('buckets') == reference['buckets']
    return dict(registered_while_waiting=registered,
                acceptance=dict(lane=lane_pre, epoch=epoch_pre, edition=edition_pre,
                                query_delay_ms=0, water=target_water),
                response=dict(status=box['status'], lane=payload.get('lane'),
                             epoch=payload.get('epoch'), edition=payload.get('edition'),
                             query_delay_ms=payload.get('query_delay_ms'),
                             water=payload.get('water'), waited_ms=payload.get('waited_ms'),
                             elapsed_ms=box['elapsed_ms']),
                mutations=dict(forward_lane=out_forward['lane'], forward_epoch=out_forward['epoch'],
                               back_lane=out_back['lane'], back_epoch=out_back['epoch'],
                               current_lane=current['lane'], current_epoch=current['epoch'],
                               current_edition=current['edition'],
                               current_delay=current['query_delay_ms']),
                buckets_exact_match=exact,
                reference_count=len(reference['buckets']), response_count=len(payload.get('buckets', [])))


def run_drill(writers=8, query_count=24, interval_ms=6, wait_ms=250, recover_count=12,
              timeout_p95_limit=350.0, write_p99_limit=350.0):
    checks = []

    def check(name, passed, detail=None):
        # Record every verdict so one flaky phase cannot hide the rest of the
        # evidence; main() turns evidence['ok'] into a non-zero exit.
        checks.append(dict(name=name, passed=bool(passed), detail=detail))

    prefix = 'wait-' + uuid4().hex[:10]
    initial_route = panel()['route']
    initial_lane = initial_route['lane']
    confirmed = []
    lock = threading.Lock()
    stopped = threading.Event()
    pool = ThreadPoolExecutor(max_workers=writers + 2)
    writing = [pool.submit(drill_writer, prefix, worker, stopped, confirmed, lock)
               for worker in range(writers)]
    evidence = dict(prefix=prefix, writers=writers, initial_lane=initial_lane,
                    params=dict(query_count=query_count, interval_ms=interval_ms,
                                wait_ms=wait_ms, recover_count=recover_count),
                    checks=checks)
    try:
        # Loosen the switch guard and pin the read pacing before the load
        # starts (mirroring exercise.run): the seed max_lag=8 would otherwise
        # race the certificate distance against eight continuous writers.
        edit_retry(hold=False, query_delay_ms=0, max_lag=32)
        sleep(0.8)
        # Drain the warm-up backlog and settle on the rollup lane so the wait
        # scenario exercises rollup catch-up exactly as the clerk's receipt read.
        catch_deadline = monotonic() + 8
        state = panel()
        while state['rollup_water'] < state['source_water'] and monotonic() < catch_deadline:
            sleep(0.03)
            state = panel()
        ensure_lane('rollup')
        sleep(0.1)

        # --- Pause rollup and pin the frozen line W0 -----------------------
        edit_retry(hold=True, query_delay_ms=0, max_lag=32)
        w0 = wait_rollup_frozen()
        edition_paused = panel()['route']['edition']

        # Recovery targets: the first `recover_count` fresh receipt numbers past
        # the frozen line (contiguous global seq space, our writers only).
        target_deadline = monotonic() + 3
        a_targets = []
        while len(a_targets) < recover_count and monotonic() < target_deadline:
            seqs = sorted(row['receipt']['seq'] for row in confirmed if row['receipt']['seq'] > w0)
            a_targets = seqs[:recover_count]
            if len(a_targets) < recover_count:
                sleep(0.01)
        check('recovery_targets_collected', len(a_targets) == recover_count,
              dict(w0=w0, have=len(a_targets)))
        b_targets = [w0 + 10_000 + i for i in range(query_count - recover_count)]

        # --- Schedule the 24 overlapping queries at 6 ms slots -------------
        base = monotonic() + 0.12
        slots = [base + i * interval_ms / 1000 for i in range(query_count)]
        boxes = [None] * query_count

        def query_worker(index, target, group, slot):
            wait_until(slot)
            path = (f'/v1/buckets?start={START}&end={START + 480}'
                    f'&minimum={target}&wait_ms={wait_ms}')
            try:
                status, payload, elapsed = http_get_timed(path, timeout=wait_ms / 1000 + 4)
                boxes[index] = dict(index=index, group=group, target=target, status=status,
                                    payload=payload, elapsed_ms=elapsed)
            except Exception as error:  # noqa: BLE001 - recorded as drill failure evidence
                boxes[index] = dict(index=index, group=group, target=target, status=0,
                                    error=repr(error), elapsed_ms=None)

        threads = []
        for i in range(query_count):
            group = 'recover' if i < recover_count else 'paused'
            target = a_targets[i] if i < recover_count else b_targets[i - recover_count]
            thread = threading.Thread(target=query_worker, args=(i, target, group, slots[i]),
                                      name=f'wait-q{i}', daemon=True)
            thread.start()
            threads.append(thread)

        # --- Feedback-driven hold transitions -------------------------------
        # Do not release the pause until every recovery query is observed in
        # the API's wait registry: that guarantees each A request actually
        # waited on the frozen rollup line instead of finding it already caught.
        control_info = {}

        def control_loop():
            wanted = set(a_targets)
            deadline = monotonic() + 1.0
            while monotonic() < deadline:
                active = {item['required'] for item in panel()['waits']['active_detail']}
                if wanted <= active:
                    control_info['all_registered_at'] = round((monotonic() - base) * 1000, 1)
                    break
                sleep(0.005)
            else:
                control_info['registration_timeout'] = True
            resumed = edit_retry(hold=False, query_delay_ms=0, max_lag=32)
            control_info['resume_edition'] = resumed['edition']
            resume_at = monotonic()
            done_deadline = resume_at + 3.0
            while monotonic() < done_deadline:
                if all(boxes[i] is not None for i in range(recover_count)):
                    break
                sleep(0.005)
            control_info['recover_settled_ms'] = round((monotonic() - resume_at) * 1000, 1)
            repaused = edit_retry(hold=True, query_delay_ms=0, max_lag=32)
            control_info['repause_edition'] = repaused['edition']

        control_thread = threading.Thread(target=control_loop, daemon=True, name='wait-control')
        control_thread.start()

        # Settings mutation lands after the last query slot plus an acceptance
        # margin, so all 24 requests have snapshotted delay=0 while the timeout
        # batch is still waiting on the old edition.
        mutation_holder = {}

        def mutation_loop():
            wait_until(slots[-1] + 0.06)
            mutation_holder['mutation'] = edit_retry(query_delay_ms=11, hold=True, max_lag=32)

        mutation_thread = threading.Thread(target=mutation_loop, daemon=True, name='wait-mutation')
        mutation_thread.start()

        # Already-readable control reads interleaved before the settings mutation.
        readable_results = []

        def readable_controls():
            for offset in (0.030, 0.070, 0.110, 0.150):
                wait_until(base + offset)
                path = f'/v1/buckets?start={START}&end={START + 480}'
                status, payload, elapsed = http_get_timed(path)
                readable_results.append(dict(offset_ms=round(offset * 1000), status=status,
                                             elapsed_ms=elapsed, water=payload.get('water'),
                                             waited_ms=payload.get('waited_ms')))
            # A wait request whose level is already covered must not wait.
            wait_until(base + 0.160)
            path = (f'/v1/buckets?start={START}&end={START + 480}'
                    f'&minimum=0&wait_ms={wait_ms}')
            status, payload, elapsed = http_get_timed(path)
            readable_results.append(dict(offset_ms=160, status=status, elapsed_ms=elapsed,
                                         water=payload.get('water'), waited_ms=payload.get('waited_ms'),
                                         wait_parameter=True))

        readable_thread = threading.Thread(target=readable_controls, daemon=True)
        readable_thread.start()

        for thread in threads:
            thread.join(timeout=wait_ms / 1000 + 6)
        readable_thread.join(timeout=5)
        mutation_thread.join(timeout=8)
        control_thread.join(timeout=12)

        mutation = mutation_holder.get('mutation') or {}
        wave = [box for box in boxes if box is not None]
        check('all_queries_returned', len(wave) == query_count, dict(returned=len(wave)))
        check('control_registered_all_recovery', not control_info.get('registration_timeout'),
              control_info)
        send_span_ms = round((slots[-1] - slots[0]) * 1000, 3)
        evidence['wave_schedule'] = dict(interval_ms=interval_ms, send_span_ms=send_span_ms,
                                         base=base, edition_paused=edition_paused,
                                         edition_mutation=mutation.get('edition'),
                                         control=control_info)

        recover_rows = [b for b in wave if b['group'] == 'recover']
        paused_rows = [b for b in wave if b['group'] == 'paused']

        # --- Recovery batch assertions --------------------------------------
        recover_ok = []
        for row in recover_rows:
            payload = row.get('payload') or {}
            ok_status = row.get('status') == 200
            snapshot_delay = payload.get('query_delay_ms') == 0
            correct_lane = payload.get('lane') == 'rollup'
            reconstructed = expected_prefix_buckets(confirmed, payload.get('water', 0), prefix)
            actual = prefix_rows(payload.get('buckets', []), prefix)
            content_match = actual == reconstructed
            waited = payload.get('waited_ms') or 0
            recover_ok.append(dict(index=row['index'], target=row['target'], status=row.get('status'),
                                   elapsed_ms=row.get('elapsed_ms'), waited_ms=waited,
                                   water=payload.get('water'), epoch=payload.get('epoch'),
                                   edition=payload.get('edition'),
                                   query_delay_ms=payload.get('query_delay_ms'),
                                   snapshot_pinned=snapshot_delay and correct_lane,
                                   content_match=content_match,
                                   buckets=len(actual)))
        evidence['recover_batch'] = recover_ok
        check('recover_all_200', all(r['status'] == 200 for r in recover_ok), recover_ok)
        check('recover_waited_for_catchup', all((r['waited_ms'] or 0) >= 5 for r in recover_ok),
              [r['waited_ms'] for r in recover_ok])
        check('recover_pinned_snapshot', all(r['snapshot_pinned'] for r in recover_ok), recover_ok)
        check('recover_buckets_match_receipts', all(r['content_match'] for r in recover_ok),
              [r['index'] for r in recover_ok if not r['content_match']])
        check('recover_within_budget', all(r['elapsed_ms'] is not None and r['elapsed_ms'] <= wait_ms + 120
                                           for r in recover_ok),
              [r['elapsed_ms'] for r in recover_ok])

        # --- Timeout batch metrics ------------------------------------------
        timeout_values = [r['elapsed_ms'] for r in paused_rows if r.get('elapsed_ms') is not None]
        p95 = percentile(timeout_values, 0.95)
        p95_nearest = percentile(timeout_values, 0.95)
        timeout_detail = []
        all_425 = True
        observed_max = 0
        for row in paused_rows:
            payload = row.get('payload') or {}
            is_425 = row.get('status') == 425 and payload.get('code') == 'water_pending'
            all_425 = all_425 and is_425
            observed_max = max(observed_max, payload.get('water', 0))
            timeout_detail.append(dict(index=row['index'], target=row['target'],
                                       status=row.get('status'), code=payload.get('code'),
                                       elapsed_ms=row.get('elapsed_ms'),
                                       waited_ms=payload.get('waited_ms'),
                                       observed_water=payload.get('water'),
                                       required=payload.get('required'), lane=payload.get('lane'),
                                       edition=payload.get('edition'),
                                       query_delay_ms=payload.get('query_delay_ms'),
                                       timed_out=payload.get('timed_out')))
        evidence['timeout_batch'] = dict(count=len(paused_rows), values_ms=timeout_values,
                                         p95_ms=p95, p95_nearest_rank_ms=p95_nearest,
                                         max_ms=round(max(timeout_values), 3) if timeout_values else None,
                                         limit_ms=timeout_p95_limit, observed_water_max=observed_max,
                                         rows=timeout_detail)
        check('timeout_all_425', all_425, timeout_detail)
        check('timeout_carries_observed_water',
              all((r['payload'] or {}).get('water', 0) < r['target'] for r in paused_rows), timeout_detail)
        check('timeout_snapshot_delay_pinned',
              all((r['payload'] or {}).get('query_delay_ms') == 0 for r in paused_rows), timeout_detail)
        check('timeout_p95_within_limit', p95 is not None and p95 <= timeout_p95_limit,
              dict(p95=p95, values=timeout_values))

        # --- Already-readable controls --------------------------------------
        evidence['readable_controls'] = readable_results
        check('readable_all_200', len(readable_results) == 5
              and all(r['status'] == 200 for r in readable_results), readable_results)
        check('readable_fast', all(r['elapsed_ms'] <= 120 for r in readable_results), readable_results)
        zero_wait = readable_results[-1]
        check('already_covered_does_not_wait', zero_wait['status'] == 200 and (zero_wait['waited_ms'] or 0) == 0,
              zero_wait)

        # --- Early disconnect -----------------------------------------------
        try:
            disconnect = disconnect_probe()
            evidence['disconnect'] = disconnect
            check('disconnect_cleaned_up', disconnect['drained'], disconnect)
        except Exception as error:  # noqa: BLE001
            evidence['disconnect_error'] = repr(error)
            check('disconnect_cleaned_up', False, repr(error))

        # --- Pinning across switches and settings changes -------------------
        try:
            pin = pinning_probe(prefix, confirmed)
            evidence['pin_under_mutation'] = pin
            check('pin_registered_while_waiting', pin['registered_while_waiting'], pin)
            check('pin_kept_acceptance_lane_epoch_edition',
                  pin['response']['status'] == 200
                  and pin['response']['lane'] == pin['acceptance']['lane']
                  and pin['response']['epoch'] == pin['acceptance']['epoch']
                  and pin['response']['edition'] == pin['acceptance']['edition']
                  and pin['response']['query_delay_ms'] == 0
                  and pin['response']['water'] == pin['acceptance']['water'], pin)
            check('pin_buckets_exact_snapshot', pin['buckets_exact_match'], pin)
            check('mutations_actually_happened',
                  pin['mutations']['current_lane'] == pin['acceptance']['lane']
                  and pin['mutations']['current_epoch'] > pin['acceptance']['epoch'], pin)
        except Exception as error:  # noqa: BLE001
            evidence['pin_error'] = repr(error)
            check('pin_under_mutation', False, repr(error))

    finally:
        stopped.set()
        writing_results = [future.result() for future in writing]
        pool.shutdown(wait=True)
        # Restore control state and let rollup drain everything.
        restore = {}
        try:
            edit(hold=False, query_delay_ms=0, max_lag=32)
            water = max((row['receipt']['seq'] for row in confirmed), default=0)
            catchup_deadline = monotonic() + 15
            st = panel()
            while st['rollup_water'] < water and monotonic() < catchup_deadline:
                sleep(0.05)
                st = panel()
            if panel()['route']['lane'] != initial_lane:
                switch_lane(initial_lane)
            final_state = panel()
            restore = dict(restored_lane=final_state['route']['lane'],
                           edition=final_state['route']['edition'],
                           hold=final_state['route']['hold'],
                           query_delay_ms=final_state['route']['query_delay_ms'],
                           source_water=final_state['source_water'],
                           rollup_water=final_state['rollup_water'])
            # Final cross-lane recomputation for this prefix. The writer areas
            # are ``<prefix>-low`` / ``<prefix>-high`` (not the prefix itself),
            # so read unfiltered and filter on the client like exercise.run.
            final_water = max(final_state['source_water'], water)
            expected = expected_prefix_buckets(confirmed, final_water, prefix)
            side_match = {}
            for lane in ('journal', 'rollup'):
                rows = inspect(lane, at=final_water)['buckets']
                side_match[lane] = prefix_rows(rows, prefix) == expected
            restore['buckets_match'] = side_match
        except Exception as error:  # noqa: BLE001
            restore['error'] = repr(error)
        evidence['restore'] = restore

    # Write latency over every ordinary first write (201), mirroring exercise.run.
    write_p99 = p99(confirmed) if confirmed else None
    write_values = sorted(round((row['end'] - row['start']) * 1000, 3) for row in confirmed)
    write_max = round(write_values[-1], 3) if write_values else None
    evidence['writes'] = dict(count=len(confirmed), p99_ms=write_p99, max_ms=write_max,
                              limit_ms=write_p99_limit)
    check('write_p99_within_limit', write_p99 is not None and write_p99 <= write_p99_limit,
          dict(p99=write_p99, max=write_max, count=len(confirmed)))
    if 'buckets_match' in restore:
        check('final_both_lanes_match_recomputed', all(restore['buckets_match'].values()),
              restore['buckets_match'])

    evidence['ok'] = all(item['passed'] for item in checks)
    return evidence


def main(argv=None):
    global ROOT
    parser = argparse.ArgumentParser(description='折汞待水位长查询 24 路重叠演练')
    parser.add_argument('--api', default=ROOT, help='API 根地址（默认取 MF_API 或 http://api:8080）')
    parser.add_argument('--writers', type=int, default=8)
    parser.add_argument('--queries', type=int, default=24)
    parser.add_argument('--interval-ms', type=float, default=6.0)
    parser.add_argument('--wait-ms', type=int, default=250)
    parser.add_argument('--recover-count', type=int, default=12)
    parser.add_argument('--timeout-p95-ms', type=float, default=350.0)
    parser.add_argument('--write-p99-ms', type=float, default=350.0)
    parser.add_argument('--trace', type=str, help='把完整证据写入该路径')
    args = parser.parse_args(argv)

    # exercise.client.ROOT is read at import time; honor --api by overriding the
    # module constants used by the helpers in this module and by exercise.client.
    import exercise.client as client_module
    ROOT = args.api.rstrip('/')
    client_module.ROOT = ROOT

    evidence = run_drill(writers=args.writers, query_count=args.queries,
                         interval_ms=args.interval_ms, wait_ms=args.wait_ms,
                         recover_count=args.recover_count,
                         timeout_p95_limit=args.timeout_p95_ms,
                         write_p99_limit=args.write_p99_ms)
    text = json.dumps(evidence, ensure_ascii=False, indent=2)
    if args.trace:
        with open(args.trace, 'w', encoding='utf-8') as handle:
            handle.write(text)
    print(text)
    if not evidence['ok']:
        failed = [item['name'] for item in evidence['checks'] if not item['passed']]
        print(f'WAIT_DRILL_FAILED: {failed}', file=sys.stderr)
        return 1
    print('WAIT_DRILL_OK', file=sys.stderr)
    return 0


if __name__ == '__main__':
    sys.exit(main())
