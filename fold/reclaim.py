"""在线回收（Redis 修订流已消费段安全回收）。

安全模型
--------
Redis 流 ``mercury:revisions:v1`` 里的每条消息都携带修订 ``seq`` 与回执链
``digest``。一条流消息只有同时满足以下条件才允许回收：

1. 事件可解析，且序号/摘要形态合法；
2. 原始账 ``revisions`` 中存在同一 ``seq``，且 ``digest`` 与事件一致；
3. 滚算账 ``application`` 中存在同一 ``seq``，且 ``digest`` 与事件一致
   （即该修订已经按顺序持久应用，桶步进与消费位置都已落库）。

预览会把当时的安全集合冻结成一张 ``reclaim_plans`` 计划（含边界水位、
逐消息 ID/身份指纹）。执行时只删除计划授权的那些流 ID，并在删除前再次
逐条核对两侧身份与冻结边界；预览之后新写入、新应用的消息即使已经安全，
也不属于本次计划范围，留给下一次回收。

任何一侧进度无法确认（数据库/总线不可达、游标不可读、身份依据缺失）时，
不执行任何删除，返回 ``reclaim_progress_unconfirmed`` 结构化结果。
XDEL 按精确流 ID 删除且天然幂等，同一确认令牌重复执行返回原结果，
重复运行命令安全。
"""

import argparse
import hashlib
import json
import sys
import uuid
from datetime import datetime, timezone

import psycopg
import redis
from psycopg.types.json import Jsonb
from psycopg_pool import PoolTimeout

from fold.errors import Reject
from fold.operator_log import log
from fold.revisions import water
from fold.roll_query import cursor
from fold.settings import settings
from fold.shared import STREAM, Stores, message_bus

SCAN_BATCH = 500
DELETE_BATCH = 200
UNCONFIRMED_SAMPLE_LIMIT = 50

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS reclaim_plans (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  token text UNIQUE NOT NULL,
  status text NOT NULL DEFAULT 'planned'
    CHECK (status IN ('planned', 'completed', 'failed')),
  mode text NOT NULL DEFAULT 'frozen_plan',
  boundary_seq bigint NOT NULL,
  stream_key text NOT NULL,
  fingerprint text NOT NULL,
  candidates jsonb NOT NULL,
  preview jsonb NOT NULL,
  result jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  executed_at timestamptz
);
CREATE INDEX IF NOT EXISTS reclaim_plans_latest ON reclaim_plans (id DESC);
"""


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def ensure_schema(db):
    db.execute(SCHEMA_SQL)


def _unconfirmed(stage, message, **details):
    raise Reject(409, 'reclaim_progress_unconfirmed', outcome='progress_unconfirmed',
                 stage=stage,
                 message=message + ' 本次未删除任何消息。',
                 advice='值班处置：确认两台 PostgreSQL（journal/rollup）与 Redis 总线 bus 可达、'
                        '两侧水位与消费位置可读后，重新调用预览并确认回收；重复运行预览不会删除消息。',
                 **details)


def scan_stream(bus):
    """按 ID 顺序分页枚举流中全部条目，返回 [(redis_id, fields), ...]。"""
    entries = []
    exclusive = None
    while True:
        if exclusive is None:
            page = bus.xrange(STREAM, min='-', max='+', count=SCAN_BATCH)
        else:
            page = bus.xrange(STREAM, min=f'({exclusive}', max='+', count=SCAN_BATCH)
        if not page:
            break
        entries.extend(page)
        last_id = page[-1][0]
        if len(page) < SCAN_BATCH:
            break
        exclusive = last_id
    return entries


def decode_event(fields):
    raw = fields.get('event')
    if not isinstance(raw, str):
        return None
    try:
        event = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if not isinstance(event, dict):
        return None
    seq = event.get('seq')
    if type(seq) is not int or seq < 1:
        return None
    digest = event.get('digest')
    if not isinstance(digest, str) or len(digest) != 64:
        return None
    return event


def gather(stores, bus):
    """读取当前进度并把流中每条消息分类。

    返回 ``(view, classified)``：view 是可对外展示的范围快照，
    classified 是逐条目分类（含内部身份摘要，供计划冻结与执行复核）。
    进度依据无法确认时抛出 Reject(reclaim_progress_unconfirmed)。
    """
    try:
        with stores.journal.connection() as source, stores.rollup.connection() as replica:
            route = settings(source)
            source_water = water(source)
            sent_water = source.execute('SELECT water FROM emitted').fetchone()['water']
            mark = cursor(replica)
            rollup_water = mark['water']

            entries_raw = scan_stream(bus)

            parsed = []
            seqs = set()
            for rid, fields in entries_raw:
                event = decode_event(fields)
                if event is None:
                    parsed.append(dict(id=rid, seq=None, digest=None, event=None))
                else:
                    parsed.append(dict(id=rid, seq=event['seq'], digest=event['digest'], event=event))
                    seqs.add(event['seq'])

            seq_list = sorted(seqs)
            if seq_list:
                journal_rows = source.execute(
                    'SELECT seq, digest FROM revisions WHERE seq = ANY(%s)', (seq_list,)).fetchall()
                rollup_rows = replica.execute(
                    'SELECT seq, digest FROM application WHERE seq = ANY(%s)', (seq_list,)).fetchall()
            else:
                journal_rows, rollup_rows = [], []
            journal_digests = {row['seq']: row['digest'] for row in journal_rows}
            rollup_digests = {row['seq']: row['digest'] for row in rollup_rows}
    except Reject:
        raise
    except (psycopg.Error, PoolTimeout) as exc:
        _unconfirmed('databases', '无法读取两侧持久化进度（原始账/滚算账），不能确认可回收范围。',
                     error=type(exc).__name__)
    except redis.RedisError as exc:
        _unconfirmed('message_bus', '无法扫描 Redis 修订流，不能确认可回收范围。',
                     error=type(exc).__name__)

    classified = []
    for item in parsed:
        rid, seq, digest = item['id'], item['seq'], item['digest']
        if seq is None:
            classified.append(dict(id=rid, seq=None, digest=None, state='unconfirmed',
                                   reason='unparseable_event'))
            continue
        journal_digest = journal_digests.get(seq)
        rollup_digest = rollup_digests.get(seq)
        if journal_digest == digest and rollup_digest == digest:
            state, reason = 'safe', 'dual_identity_confirmed'
        elif seq > rollup_water or rollup_digest is None:
            state, reason = 'pending', 'applied_water_not_reached'
        elif journal_digest != digest:
            state, reason = 'unconfirmed', 'journal_digest_mismatch'
        elif rollup_digest != digest:
            state, reason = 'unconfirmed', 'rollup_digest_mismatch'
        else:
            state, reason = 'unconfirmed', 'identity_unconfirmed'
        classified.append(dict(id=rid, seq=seq, digest=digest, state=state, reason=reason))

    safe = [item for item in classified if item['state'] == 'safe']
    pending = [item for item in classified if item['state'] == 'pending']
    unconfirmed = [item for item in classified if item['state'] == 'unconfirmed']

    view = {
        'kind': 'reclaim_scope',
        'stream': STREAM,
        'stream_entries': len(classified),
        'observed_at': now_iso(),
        'progress': {
            'source_water': source_water,
            'sent_water': sent_water,
            'rollup_water': rollup_water,
            'cursor_redis_id': mark['redis_id'],
            'duplicates': mark['duplicates'],
            'hold': bool(route['hold']),
            'lane': route['lane'],
            'edition': route['edition'],
        },
        'scope': {
            'boundary_seq': rollup_water,
            'safe_entries': len(safe),
            'safe_seqs': len({item['seq'] for item in safe}),
            'pending_entries': len(pending),
            'pending_seqs': len({item['seq'] for item in pending}),
            'unconfirmed_entries': len(unconfirmed),
            'first_stream_id': classified[0]['id'] if classified else None,
            'last_stream_id': classified[-1]['id'] if classified else None,
            'first_safe_id': safe[0]['id'] if safe else None,
            'last_safe_id': safe[-1]['id'] if safe else None,
        },
        'unconfirmed_sample': [
            {'id': item['id'], 'seq': item['seq'], 'reason': item['reason']}
            for item in unconfirmed[:UNCONFIRMED_SAMPLE_LIMIT]
        ],
    }
    return view, classified


def _fingerprint(boundary, candidates):
    material = STREAM + '|' + str(boundary) + '|' + ','.join(c['id'] for c in candidates)
    return hashlib.sha256(material.encode()).hexdigest()


def preview(stores, bus, issue=True, mode='frozen_plan'):
    """操作者预览当前可回收范围；issue=True 时冻结一张确认计划并返回令牌。

    mode='frozen_plan' 用于先预览、后持令牌确认的两步流程；
    mode='current_scope' 用于无令牌的即时命令（预览与执行紧邻，仍冻结同一快照）。
    """
    view, classified = gather(stores, bus)
    if not issue:
        return view
    safe = [item for item in classified if item['state'] == 'safe']
    candidates = [{'id': item['id'], 'seq': item['seq'], 'digest': item['digest']} for item in safe]
    token = 'rp-' + uuid.uuid4().hex
    fingerprint = _fingerprint(view['scope']['boundary_seq'], candidates)
    try:
        with stores.journal.connection() as db:
            ensure_schema(db)
            db.execute(
                '''INSERT INTO reclaim_plans
                   (token, status, mode, boundary_seq, stream_key, fingerprint, candidates, preview)
                   VALUES (%s, 'planned', %s, %s, %s, %s, %s, %s)''',
                (token, mode, view['scope']['boundary_seq'], STREAM, fingerprint,
                 Jsonb(candidates), Jsonb(view)))
    except (psycopg.Error, PoolTimeout) as exc:
        _unconfirmed('journal_plan', '确认计划无法落库，不能进入确认回收。', error=type(exc).__name__)
    view['confirm_token'] = token
    view['fingerprint'] = 'sha256:' + fingerprint
    view['plan_created_at'] = now_iso()
    return view


def _summary_from_plan(plan):
    result = plan['result'] if isinstance(plan['result'], dict) else None
    return {
        'token': plan['token'],
        'status': plan['status'],
        'mode': plan['mode'],
        'boundary_seq': plan['boundary_seq'],
        'fingerprint': 'sha256:' + plan['fingerprint'],
        'candidate_count': len(plan['candidates']) if plan['candidates'] else 0,
        'created_at': plan['created_at'].astimezone(timezone.utc).isoformat(timespec='milliseconds')
        if plan['created_at'] else None,
        'executed_at': plan['executed_at'].astimezone(timezone.utc).isoformat(timespec='milliseconds')
        if plan['executed_at'] else None,
        'outcome': (result or {}).get('outcome'),
        'deleted_entries': (result or {}).get('deleted_entries'),
        'remaining_pending_entries': (result or {}).get('remaining', {}).get('pending_entries') if result else None,
    }


def latest_summary(db):
    """在给定原始账连接上读取最近一次已完成回收的摘要（供状态页高频采样）。

    只取 completed 计划：预览会签发 planned 计划，但值班业务结果以实际
    执行并写入 result 的回收为准；具体令牌（含 planned）可用结果入口回看。
    """
    row = db.execute(
        "SELECT * FROM reclaim_plans WHERE status='completed' ORDER BY id DESC LIMIT 1").fetchone()
    return _summary_from_plan(row) if row else None


def latest(stores):
    """供 /v1/reclaim 使用：最近一次计划结果。"""
    try:
        with stores.journal.connection() as db:
            ensure_schema(db)
            return {'last_plan': latest_summary(db)}
    except (psycopg.Error, PoolTimeout) as exc:
        return {'last_plan': None, 'error': type(exc).__name__}


def overview(stores, bus):
    """值班状态入口：当前实时范围分类 + 最近一次回收计划结果（不签发新计划）。"""
    view, _classified = gather(stores, bus)
    try:
        with stores.journal.connection() as db:
            ensure_schema(db)
            view['last_plan'] = latest_summary(db)
    except (psycopg.Error, PoolTimeout) as exc:
        view['last_plan'] = None
        view['last_plan_error'] = type(exc).__name__
    return view


def get_result(stores, token):
    with stores.journal.connection() as db:
        ensure_schema(db)
        plan = db.execute('SELECT * FROM reclaim_plans WHERE token=%s', (token,)).fetchone()
    if plan is None:
        raise Reject(404, 'reclaim_plan_not_found', token=token,
                     message='找不到该回收确认令牌；请重新预览当前可回收范围。')
    return {'plan': _summary_from_plan(plan),
            'candidates': plan['candidates'],
            'preview': plan['preview'],
            'result': plan['result']}


def execute_token(stores, bus, token):
    """按预览冻结的计划执行回收；进度变化也只处理冻结安全范围。"""
    if not isinstance(token, str) or not token.strip() or len(token) > 128:
        raise Reject(400, 'invalid_confirm_token',
                     message='回收确认令牌无效，请先预览可回收范围。')
    token = token.strip()
    with stores.journal.connection() as db:
        ensure_schema(db)
        plan = db.execute('SELECT * FROM reclaim_plans WHERE token=%s FOR UPDATE', (token,)).fetchone()
        if plan is None:
            raise Reject(404, 'reclaim_plan_not_found', token=token,
                         message='回收确认令牌不存在或已失效；请重新预览后再确认。')

        if plan['status'] == 'completed' and isinstance(plan['result'], dict):
            cached = dict(plan['result'])
            cached['idempotent'] = True
            cached['repeated'] = True
            return cached

        candidates = plan['candidates'] or []
        boundary = plan['boundary_seq']

        # 执行前重新确认整体进度与每条授权消息的当前身份（此时若进度依据
        # 不可读，gather 会抛出 progress_unconfirmed，且尚未删除任何消息）。
        view, classified = gather(stores, bus)
        live = {item['id']: item for item in classified}

        to_delete = []
        already_absent = 0
        skipped = []
        for candidate in candidates:
            cid = candidate['id']
            current = live.get(cid)
            if current is None:
                already_absent += 1
                continue
            if current['seq'] is None or current['seq'] > boundary:
                skipped.append({'id': cid, 'seq': current['seq'], 'reason': 'outside_frozen_scope'})
                continue
            if current['state'] != 'safe' or current['digest'] != candidate.get('digest'):
                skipped.append({'id': cid, 'seq': current['seq'],
                                'reason': current.get('reason') or 'identity_not_confirmed'})
                continue
            to_delete.append(cid)

        batches = []
        xdel_reported = 0
        try:
            for start in range(0, len(to_delete), DELETE_BATCH):
                chunk = to_delete[start:start + DELETE_BATCH]
                removed = bus.xdel(STREAM, *chunk)
                xdel_reported += removed
                batches.append({'requested': len(chunk), 'deleted': removed})
        except redis.RedisError as exc:
            db.execute("UPDATE reclaim_plans SET status='failed' WHERE token=%s", (token,))
            raise Reject(503, 'reclaim_execution_interrupted', outcome='retryable',
                         token=token, deleted_reported=xdel_reported,
                         message='回收在删除阶段中断，可能已删除部分已确认消息；'
                                 '同一确认令牌可安全重复执行，不会误删待处理消息。',
                         error=type(exc).__name__) from exc

        # 删除后复核：以流中实际剩余为准记录本次真实回收范围。
        post_view, post_classified = gather(stores, bus)
        post_ids = {item['id'] for item in post_classified}
        removed_ids = [cid for cid in to_delete if cid not in post_ids]
        remaining = dict(post_view['scope'], stream_entries=post_view['stream_entries'])

        result = {
            'ok': True,
            'kind': 'reclaim_result',
            'outcome': 'reclaimed' if removed_ids else 'nothing_to_reclaim',
            'status': 'completed',
            'mode': plan['mode'] or 'frozen_plan',
            'idempotent': False,
            'repeated': False,
            'token': token,
            'stream': STREAM,
            'finished_at': now_iso(),
            'scope': {
                'boundary_seq': boundary,
                'fingerprint': 'sha256:' + plan['fingerprint'],
                'authorized_entries': len(candidates),
                'first_authorized_id': candidates[0]['id'] if candidates else None,
                'last_authorized_id': candidates[-1]['id'] if candidates else None,
            },
            'counts': {
                'authorized': len(candidates),
                'deleted_entries': len(removed_ids),
                'xdel_reported': xdel_reported,
                'already_absent': already_absent,
                'skipped_unsafe': len(skipped),
            },
            'deleted_entries': len(removed_ids),
            'already_absent': already_absent,
            'skipped_unsafe': len(skipped),
            'skipped_detail': skipped[:UNCONFIRMED_SAMPLE_LIMIT],
            'batches': batches,
            'actual_range': {
                'first_deleted_id': removed_ids[0] if removed_ids else None,
                'last_deleted_id': removed_ids[-1] if removed_ids else None,
            },
            'removed_ids': removed_ids,
            'preserved': {
                'boundary_seq': boundary,
                'entries_beyond_boundary_remaining': sum(
                    1 for item in post_classified
                    if item['seq'] is not None and item['seq'] > boundary),
                'pending_entries_remaining': remaining['pending_entries'],
                'pending_seqs_remaining': remaining['pending_seqs'],
                'unconfirmed_entries_remaining': remaining['unconfirmed_entries'],
            },
            'remaining': remaining,
            'progress_after': post_view['progress'],
        }

        db.execute('UPDATE reclaim_plans SET status=%s, result=%s, executed_at=now() WHERE token=%s',
                   ('completed', Jsonb(result), token))
        log(db, 'reclaim',
            token=token, mode=result['mode'], outcome=result['outcome'],
            boundary=boundary, authorized=len(candidates),
            deleted=len(removed_ids), already_absent=already_absent,
            skipped=len(skipped),
            first_deleted=result['actual_range']['first_deleted_id'],
            last_deleted=result['actual_range']['last_deleted_id'],
            pending_remaining=remaining['pending_entries'],
            stream_remaining=remaining['stream_entries'])
        return result


def run_now(stores, bus):
    """无确认令牌时的即时回收：当场预览冻结并立即执行当前安全范围。

    供值班命令 ``python -m fold.reclaim run`` 与无令牌 POST 使用；
    重复运行时若已无可删消息，返回 ``nothing_to_reclaim`` 且删除 0 条。
    """
    plan_view = preview(stores, bus, issue=True, mode='current_scope')
    return execute_token(stores, bus, plan_view['confirm_token'])


def _cli(argv=None):
    parser = argparse.ArgumentParser(
        prog='python -m fold.reclaim',
        description='折汞 Redis 修订流已消费段安全回收（不带子命令等价于 run：回收当前安全范围，可重复运行）')
    sub = parser.add_subparsers(dest='command')
    sub.add_parser('preview', help='只显示当前可回收范围并签发确认令牌')
    run_parser = sub.add_parser('run', help='执行回收（不带 --token 时回收当前安全范围）')
    run_parser.add_argument('--token', help='预览返回的 confirm_token；提供后按冻结范围执行')
    args = parser.parse_args(argv)
    if args.command is None:
        args.command = 'run'
        args.token = None

    stores = Stores(size=2)
    bus = message_bus()
    try:
        if args.command == 'preview':
            output = preview(stores, bus, issue=True)
        else:
            output = execute_token(stores, bus, args.token) if getattr(args, 'token', None) else run_now(stores, bus)
        print(json.dumps(output, ensure_ascii=False, indent=2, default=str))
        return 0
    except Reject as exc:
        packet = dict(exc.body)
        packet.setdefault('ok', False)
        packet['command_result'] = 'not_reclaimed'
        print(json.dumps(packet, ensure_ascii=False, indent=2))
        return 2
    except Exception as exc:  # 值班命令必须给出可判定的结果而不是裸栈
        packet = {'ok': False, 'code': 'reclaim_progress_unconfirmed',
                  'outcome': 'progress_unconfirmed', 'command_result': 'not_reclaimed',
                  'message': '回收前无法确认进度，本次未删除任何消息。',
                  'error': type(exc).__name__, 'detail': str(exc)}
        print(json.dumps(packet, ensure_ascii=False, indent=2))
        return 2
    finally:
        try:
            stores.journal.close()
            stores.rollup.close()
            bus.close()
        except Exception:
            pass


if __name__ == '__main__':
    sys.exit(_cli())
