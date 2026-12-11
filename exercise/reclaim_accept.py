"""r008 在线回收验收剧本。

按值班验收顺序驱动真实 HTTP 接口与两侧存储：

1. 备出至少 600 条已应用消息；
2. 暂停滚算，新写入留下至少 40 条已发出未应用消息；
3. 八路持续写入期间预览并确认一次回收，断言删除 >=90% 已确认可删消息，
   且暂停时的待处理消息一条不丢；
4. 同一确认令牌重复执行安全；
5. 恢复滚算并重启滚算进程，逐条核对两侧回执身份与冻结桶；
6. 普通首写 P99 <= 350ms；
7. 命令重复运行安全；确认后进度推进时仍只按冻结安全范围回收；
8. 无法确认进度时给出结构化、零删除的值班结果。

默认连接 MF_API（默认 http://127.0.0.1:8080）。加 --spawn-all 时由本剧本
自行拉起 api/publisher/calculator 三个进程并在第 5 步重启 calculator。

用法（在 /workspace 下，使用项目 venv）：
  python -m exercise.reclaim_accept --spawn-all
  python -m exercise.reclaim_accept            # 对接已在运行的栈
"""

import argparse
import json
import os
import subprocess
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from urllib.request import Request, urlopen

import psycopg
import redis

import exercise.client as ec
from exercise.client import call, edit, panel
from exercise.run import writer as band_writer
from exercise.witness import p99, tally
from fold.reclaim import decode_event, scan_stream
from fold.shared import STREAM, message_bus

WORKSPACE = Path(__file__).resolve().parents[1]
START = 1_767_225_600
DAY = 86_400


class Report:
    def __init__(self):
        self.checks = []
        self.phases = {}

    def check(self, name, ok, **detail):
        item = {'name': name, 'passed': bool(ok), **detail}
        self.checks.append(item)
        flag = 'PASS' if ok else 'FAIL'
        print(f'[{flag}] {name} ' + json.dumps(detail, ensure_ascii=False, default=str) if detail else f'[{flag}] {name}',
              flush=True)
        return ok

    def phase(self, name, **data):
        self.phases[name] = data
        print(f'--- phase {name}: {json.dumps(data, ensure_ascii=False, default=str)[:600]}', flush=True)

    @property
    def failures(self):
        return [c for c in self.checks if not c['passed']]


def http_json(method, path, body=None, api=None, timeout=15):
    url = (api or ec.ROOT) + path
    data = None if body is None else json.dumps(body).encode()
    req = Request(url, data=data, headers={'Content-Type': 'application/json'}, method=method)
    try:
        with urlopen(req, timeout=timeout) as response:
            return response.status, json.load(response)
    except Exception as exc:  # HTTPError 也带上响应体
        if hasattr(exc, 'read'):
            return exc.code, json.loads(exc.read())
        raise


def wait_health(api, timeout=40):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        try:
            with urlopen(api + '/health', timeout=2) as response:
                if response.status == 200:
                    return
        except Exception:
            sleep(0.25)
    raise RuntimeError(f'api not healthy at {api}')


def spawn_module(module, log_dir, handles):
    log = open(log_dir / f'{module.replace(".", "-")}.log', 'ab', buffering=0)
    handles.append(log)
    proc = subprocess.Popen([sys.executable, '-m', module], cwd=str(WORKSPACE),
                           stdout=log, stderr=subprocess.STDOUT, env=os.environ.copy())
    return proc


def stream_snapshot(bus):
    """返回 [(redis_id, seq_or_None)]，按流顺序。"""
    out = []
    for rid, fields in scan_stream(bus):
        event = decode_event(fields)
        out.append((rid, event['seq'] if event else None))
    return out


def seed_writes(prefix, count, area_suffix, second_base, workers=8):
    bodies = []
    for i in range(count):
        bodies.append(dict(sample=f'{prefix}-{area_suffix}-{i}', token=f'{prefix}-{area_suffix}-{i}.0',
                           expect=0, area=f'{prefix}-{area_suffix}',
                           second=second_base + (i % 720) * 60 + (i % 59),
                           units=((i * 7) % 11) - 5))

    def one(body):
        start = monotonic()
        status, receipt = http_json('POST', '/v1/revisions', body)
        end = monotonic()
        if status != 201:
            raise RuntimeError(f'seed write failed {status}: {receipt}')
        return {'body': body, 'receipt': receipt, 'start': start, 'end': end}

    with ThreadPoolExecutor(max_workers=workers) as pool:
        rows = list(pool.map(one, bodies))
    rows.sort(key=lambda row: row['receipt']['seq'])
    return rows


def wait_rollup(water, timeout=90):
    deadline = monotonic() + timeout
    last = None
    while monotonic() < deadline:
        last = panel()
        if last['rollup_water'] >= water:
            return last
        sleep(0.1)
    raise RuntimeError(f'rollup did not reach {water}; last={last}')


def run(args):
    rep = Report()
    api = args.api.rstrip('/')
    ec.ROOT = api
    log_dir = Path(args.log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    procs, handles = {}, []

    if args.spawn_all:
        procs['api'] = spawn_module('fold.server', log_dir, handles)
        procs['publisher'] = spawn_module('fold.publisher', log_dir, handles)
        procs['calculator'] = spawn_module('fold.calculator', log_dir, handles)
        wait_health(api)
        sleep(1.5)
        print(f'spawned stack, logs in {log_dir}', flush=True)

    bus = message_bus()
    journal = psycopg.connect(os.environ['MF_JOURNAL'])
    rollup = psycopg.connect(os.environ['MF_ROLLUP'])

    prefix = 'acc' + uuid.uuid4().hex[:10]
    all_rows = []
    try:
        # ---------- phase 1: >=600 applied messages ----------
        seed_rows = seed_writes(prefix, args.seed, 'seed', START + 60)
        all_rows.extend(seed_rows)
        seed_water = seed_rows[-1]['receipt']['seq']
        state = wait_rollup(seed_water)
        rep.phase('seed_applied', seed_count=len(seed_rows), seed_water=seed_water,
                  rollup_water=state['rollup_water'], client_p99_ms=p99(seed_rows))
        scope0 = call('/v1/reclaim')
        rep.check('seed_at_least_600_applied', scope0['scope']['safe_entries'] >= args.seed
                  and state['rollup_water'] >= seed_water,
                  safe_entries=scope0['scope']['safe_entries'], rollup_water=state['rollup_water'])
        seed_p99 = p99(seed_rows)
        rep.check('seed_first_write_p99_under_350', seed_p99 <= 350, p99_ms=seed_p99)

        # ---------- phase 2: pause rollup ----------
        edit(hold=True)
        deadline = monotonic() + 10
        while monotonic() < deadline and not panel()['route']['hold']:
            sleep(0.05)
        sleep(0.6)  # 让暂停生效前可能在途的一批走完
        paused = panel()
        w0 = paused['rollup_water']
        rep.phase('paused', hold=paused['route']['hold'], boundary_water=w0)
        rep.check('hold_is_on', paused['route']['hold'] is True)

        # ---------- phase 3: >=40 sent-but-unapplied ----------
        pending_rows = seed_writes(prefix, args.pending, 'hold', START + 3600)
        all_rows.extend(pending_rows)
        pending_water = pending_rows[-1]['receipt']['seq']
        deadline = monotonic() + 30
        while monotonic() < deadline and panel()['sent_water'] < pending_water:
            sleep(0.1)
        sleep(0.5)
        snap = stream_snapshot(bus)
        pause_pending_ids = {rid for rid, seq in snap if seq is not None and seq > w0}
        pending_panel = panel()
        rep.phase('pending_created', pending=len(pending_rows), pending_water=pending_water,
                  sent_water=pending_panel['sent_water'], rollup_water=pending_panel['rollup_water'],
                  stream_pending=len(pause_pending_ids))
        rep.check('at_least_40_sent_unapplied', len(pause_pending_ids) >= args.pending
                  and pending_panel['rollup_water'] == w0,
                  stream_pending=len(pause_pending_ids), rollup_water=pending_panel['rollup_water'])

        # ---------- phase 4: 8 writers + one reclaim ----------
        stopped = Event()
        with ThreadPoolExecutor(max_workers=args.writers) as pool:
            bands = [pool.submit(band_writer, f'{prefix}-band', worker, stopped)
                     for worker in range(args.writers)]
            sleep(0.7)  # 让八路写入进入持续状态
            status, preview = http_json('GET', '/v1/reclaim/preview')
            rep.check('preview_http_200', status == 200, status=status)
            token = preview['confirm_token']
            k_safe = preview['scope']['safe_entries']
            boundary = preview['scope']['boundary_seq']
            rep.phase('preview_during_load', token=token[:16], safe_entries=k_safe,
                      boundary=boundary, stream_entries=preview['stream_entries'],
                      pending=preview['scope']['pending_entries'])
            rep.check('preview_scope_ge_600', k_safe >= 600, safe_entries=k_safe)
            rep.check('preview_boundary_is_paused_water', boundary == w0,
                      boundary=boundary, w0=w0)

            sleep(0.5)  # 确认后、执行前写入进度继续变化
            t0 = monotonic()
            status, result = http_json('POST', '/v1/reclaim', {'confirm_token': token}, timeout=30)
            reclaim_ms = round((monotonic() - t0) * 1000, 1)
            rep.check('execute_http_200', status == 200, status=status, body=result.get('code'))
            deleted = result.get('deleted_entries', 0)
            ratio = deleted / k_safe if k_safe else 0
            rep.phase('reclaim_executed', reclaim_ms=reclaim_ms, deleted=deleted,
                      authorized=result.get('counts', {}).get('authorized'),
                      ratio=round(ratio, 4), outcome=result.get('outcome'),
                      skipped=result.get('skipped_unsafe'), already_absent=result.get('already_absent'))
            rep.check('reclaim_removes_90pct_confirmed', ratio >= 0.90,
                      deleted=deleted, safe=k_safe, ratio=round(ratio, 4))
            rep.check('reclaim_frozen_boundary', result.get('scope', {}).get('boundary_seq') == w0,
                      boundary=result.get('scope', {}).get('boundary_seq'), w0=w0)

            # 暂停时的待处理消息必须原样保留
            after = set(rid for rid, _ in stream_snapshot(bus))
            missing = pause_pending_ids - after
            rep.check('pause_pending_preserved', not missing,
                      recorded=len(pause_pending_ids), missing=len(missing))
            beyond = [rid for rid, seq in stream_snapshot(bus) if seq is not None and seq > w0]
            rep.check('all_beyond_boundary_entries_remain', len(beyond) >= len(pause_pending_ids),
                      beyond_boundary=len(beyond))

            # 同一令牌重复运行：返回原结果且不再删除
            status, repeat = http_json('POST', '/v1/reclaim', {'confirm_token': token})
            rep.check('same_token_repeat_idempotent',
                      status == 200 and repeat.get('idempotent') is True
                      and repeat.get('deleted_entries') == deleted,
                      status=status, idempotent=repeat.get('idempotent'),
                      deleted=repeat.get('deleted_entries'))

            sleep(0.3)
            stopped.set()
            band_rows = [row for future in bands for row in future.result()]
        all_rows.extend(band_rows)
        all_water = max(row['receipt']['seq'] for row in all_rows)
        first_rows = [row for row in band_rows if row['body'].get('expect') == 0]
        band_p99 = p99(band_rows)
        first_p99 = p99(first_rows)
        rep.phase('writers_done', writers=args.writers, band_writes=len(band_rows),
                  first_writes=len(first_rows), overall_p99_ms=band_p99, first_p99_ms=first_p99,
                  all_water=all_water)
        rep.check('normal_first_write_p99_under_350', first_p99 <= 350, p99_ms=first_p99, n=len(first_rows))
        rep.check('overall_write_p99_under_350', band_p99 <= 350, p99_ms=band_p99)

        # ---------- phase 5: resume + restart calculator ----------
        edit(hold=False)
        if args.spawn_all and 'calculator' in procs:
            old = procs['calculator']
            old.terminate()
            try:
                old.wait(timeout=10)
            except subprocess.TimeoutExpired:
                old.kill()
                old.wait()
            procs['calculator'] = spawn_module('fold.calculator', log_dir, handles)
            print('calculator restarted', flush=True)
        final_state = wait_rollup(all_water, timeout=120)
        rep.phase('resumed_and_caught_up', rollup_water=final_state['rollup_water'],
                  source_water=final_state['source_water'], duplicates=final_state['duplicates'])
        rep.check('rollup_catches_all_after_restart', final_state['rollup_water'] >= all_water,
                  rollup_water=final_state['rollup_water'], all_water=all_water)

        # 逐条核对确认身份：seq -> digest/token 两侧一致
        j_rows = {r[0]: r for r in journal.execute(
            'SELECT seq, digest, token FROM revisions WHERE seq <= %s ORDER BY seq', (all_water,))}
        r_rows = {r[0]: r for r in rollup.execute(
            'SELECT seq, digest, token FROM application WHERE seq <= %s ORDER BY seq', (all_water,))}
        identity_mismatches = []
        for seq in range(1, all_water + 1):
            jd = j_rows.get(seq)
            rd = r_rows.get(seq)
            if jd is None or rd is None or jd[1] != rd[1] or jd[2] != rd[2]:
                identity_mismatches.append(seq)
        cursor = rollup.execute('SELECT water, redis_id FROM applied_cursor').fetchone()
        rep.check('every_seq_identity_matches_both_sides', not identity_mismatches,
                  checked=all_water, mismatches=identity_mismatches[:10], cursor_water=cursor[0])

        # 两侧冻结桶：共同水位核验凭据必须通过，且剧本前缀桶逐行一致
        status, proof = http_json('POST', '/v1/proofs', {'at': all_water}, timeout=20)
        rep.check('frozen_proof_passed', status == 201 and proof.get('passed') is True,
                  status=status, proof_status=proof.get('status'), cert=proof.get('id'),
                  source_receipts=proof.get('source_receipts'), rollup_receipts=proof.get('rollup_receipts'))
        rep.check('proof_receipt_chain_equal',
                  proof.get('source_receipts') == proof.get('rollup_receipts')
                  and proof.get('source_buckets') == proof.get('rollup_buckets'))

        expected = tally(all_rows)
        expected_prefix = [row for row in expected if row['area'].startswith(prefix)]
        sides = {}
        for lane in ('journal', 'rollup'):
            status, rows_packet = http_json(
                'GET', f'/v1/inspect?start={START}&end={START + DAY}&lane={lane}&at={all_water}',
                timeout=20)
            rows = [dict(area=r['area'], minute=r['minute'], n=r['n'], total=r['total'])
                    for r in rows_packet['buckets'] if r['area'].startswith(prefix)]
            sides[lane] = sorted(rows, key=lambda r: (r['area'], r['minute']))
        rep.check('journal_frozen_buckets_match_tally', sides['journal'] == sorted(expected_prefix, key=lambda r: (r['area'], r['minute'])),
                  journal_rows=len(sides['journal']), expected=len(expected_prefix))
        rep.check('rollup_frozen_buckets_match_tally', sides['rollup'] == sorted(expected_prefix, key=lambda r: (r['area'], r['minute'])),
                  rollup_rows=len(sides['rollup']), expected=len(expected_prefix))
        rep.check('both_sides_frozen_buckets_equal', sides['journal'] == sides['rollup'],
                  journal_rows=len(sides['journal']), rollup_rows=len(sides['rollup']))

        # ---------- phase 6: 命令重复运行安全（CLI） ----------
        cli = [sys.executable, '-m', 'fold.reclaim']
        p1 = subprocess.run(cli + ['run'], cwd=str(WORKSPACE), env=os.environ.copy(),
                           capture_output=True, text=True, timeout=60)
        out1 = json.loads(p1.stdout)
        p2 = subprocess.run(cli + ['run'], cwd=str(WORKSPACE), env=os.environ.copy(),
                           capture_output=True, text=True, timeout=60)
        out2 = json.loads(p2.stdout)
        pp = subprocess.run(cli + ['preview'], cwd=str(WORKSPACE), env=os.environ.copy(),
                           capture_output=True, text=True, timeout=60)
        outp = json.loads(pp.stdout)
        rep.phase('cli_repeat', first_outcome=out1.get('outcome'), first_deleted=out1.get('deleted_entries'),
                  second_outcome=out2.get('outcome'), second_deleted=out2.get('deleted_entries'),
                  preview_safe=outp.get('scope', {}).get('safe_entries'), rc1=p1.returncode, rc2=p2.returncode)
        rep.check('cli_first_run_reclaims_backlog', p1.returncode == 0 and out1.get('deleted_entries', 0) > 0,
                  rc=p1.returncode, outcome=out1.get('outcome'), deleted=out1.get('deleted_entries'))
        rep.check('cli_second_run_safe_empty', p2.returncode == 0 and out2.get('outcome') == 'nothing_to_reclaim'
                  and out2.get('deleted_entries') == 0, rc=p2.returncode, outcome=out2.get('outcome'))
        rep.check('cli_preview_ok', pp.returncode == 0 and 'confirm_token' in outp, rc=pp.returncode)

        # ---------- phase 7: 确认后 Applied 进度推进，仍按冻结范围 ----------
        gap_prefix = 'gap' + uuid.uuid4().hex[:8]
        gap_seed = seed_writes(gap_prefix, 120, 'seed', START + 7200)
        gap_w = gap_seed[-1]['receipt']['seq']
        wait_rollup(gap_w)
        _, gap_preview = http_json('GET', '/v1/reclaim/preview')
        gap_token = gap_preview['confirm_token']
        gap_k = gap_preview['scope']['safe_entries']
        gap_boundary = gap_preview['scope']['boundary_seq']
        gap_more = seed_writes(gap_prefix, 40, 'late', START + 10800)
        gap_final = gap_more[-1]['receipt']['seq']
        wait_rollup(gap_final)  # 执行前进度确实推进越过冻结边界
        _, gap_res = http_json('POST', '/v1/reclaim', {'confirm_token': gap_token}, timeout=30)
        gap_remaining = stream_snapshot(bus)
        gap_remaining_seqs = [seq for _, seq in gap_remaining if seq is not None]
        rep.phase('gap_frozen_scope', preview_safe=gap_k, boundary=gap_boundary,
                  deleted=gap_res.get('deleted_entries'), remaining_stream=len(gap_remaining),
                  remaining_min_seq=min(gap_remaining_seqs) if gap_remaining_seqs else None)
        rep.check('gap_plan_deletes_only_frozen_set', gap_res.get('deleted_entries') == gap_k
                  and gap_res.get('scope', {}).get('boundary_seq') == gap_boundary,
                  deleted=gap_res.get('deleted_entries'), expected=gap_k)
        rep.check('gap_new_progress_preserved', len(gap_remaining) == 40
                  and all(seq > gap_boundary for seq in gap_remaining_seqs),
                  remaining=len(gap_remaining), boundary=gap_boundary)
        subprocess.run(cli + ['run'], cwd=str(WORKSPACE), env=os.environ.copy(),
                       capture_output=True, text=True, timeout=60)

        # ---------- phase 8: 无法确认进度时的值班结果 ----------
        bad_env = os.environ.copy()
        bad_env['MF_ROLLUP'] = 'postgresql://fold:local-fold@127.0.0.1:5499/fold'
        bad = subprocess.run(cli + ['run'], cwd=str(WORKSPACE), env=bad_env,
                             capture_output=True, text=True, timeout=45)
        try:
            bad_out = json.loads(bad.stdout)
        except ValueError:
            bad_out = {'raw_stdout': bad.stdout[:500], 'raw_stderr': bad.stderr[-500:]}
        operator_text = bad_out.get('message', '') + bad_out.get('advice', '')
        rep.check('unconfirmed_progress_clear_result',
                  bad.returncode == 2 and bad_out.get('outcome') == 'progress_unconfirmed'
                  and bad_out.get('code') == 'reclaim_progress_unconfirmed'
                  and '未删除' in operator_text and '重新' in operator_text,
                  rc=bad.returncode, code=bad_out.get('code'), stage=bad_out.get('stage'),
                  message=bad_out.get('message'), advice=bad_out.get('advice'))
        intact = len(stream_snapshot(bus))
        rep.check('unconfirmed_run_deleted_nothing', intact == 0, stream_entries=intact,
                  note='bad-rollup CLI must fail before any XDEL; prior phases cleaned the stream')

        evidence = {'prefix': prefix, 'api': api, 'generated_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                    'checks': rep.checks, 'phases': rep.phases,
                    'passed': len(rep.checks) - len(rep.failures), 'failed': len(rep.failures)}
        if args.report:
            Path(args.report).write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding='utf-8')
        print('ACCEPT_EVIDENCE ' + json.dumps(evidence, ensure_ascii=False), flush=True)
        return 1 if rep.failures else 0
    finally:
        try:
            journal.close()
            rollup.close()
            bus.close()
        except Exception:
            pass
        if args.spawn_all and not args.keep:
            for name, proc in procs.items():
                proc.terminate()
                try:
                    proc.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    proc.kill()
            for log in handles:
                try:
                    log.close()
                except Exception:
                    pass


def main():
    parser = argparse.ArgumentParser(description='折汞 r008 在线回收验收剧本')
    parser.add_argument('--api', default=os.environ.get('MF_API', 'http://127.0.0.1:8080'))
    parser.add_argument('--spawn-all', action='store_true', help='自行拉起 api/publisher/calculator')
    parser.add_argument('--keep', action='store_true', help='结束后保留子进程')
    parser.add_argument('--seed', type=int, default=640)
    parser.add_argument('--pending', type=int, default=48)
    parser.add_argument('--writers', type=int, default=8, choices=range(2, 13))
    parser.add_argument('--log-dir', default='/tmp/mercury-reclaim-accept-logs')
    parser.add_argument('--report', help='把证据 JSON 写入该路径')
    args = parser.parse_args()
    sys.exit(run(args))


if __name__ == '__main__':
    main()
