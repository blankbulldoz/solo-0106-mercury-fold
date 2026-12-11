"""`python -m exercise.acceptance` 命令行入口。"""

import argparse
import json
import sys
from pathlib import Path

from exercise.acceptance import (
    EXIT_ERROR,
    EXIT_PASS,
)
from exercise.acceptance.core import evaluate_bundle
from exercise.acceptance.render import compact_line, render_report
from exercise.acceptance.runner import AcceptanceError, run_live
from exercise.acceptance.scenario import emit_fixtures, self_test


def _load_input(path):
    data = json.loads(Path(path).read_text(encoding='utf-8'))
    if isinstance(data, dict) and isinstance(data.get('bundle'), dict) and \
            data['bundle'].get('schema', '').startswith('mercury-acceptance'):
        return data['bundle']
    return data


def _write_json(path, payload):
    Path(path).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')


def main(argv=None):
    if hasattr(sys.stdout, 'reconfigure'):
        try:
            sys.stdout.reconfigure(encoding='utf-8')
            sys.stderr.reconfigure(encoding='utf-8')
        except Exception:
            pass

    parser = argparse.ArgumentParser(
        prog='python -m exercise.acceptance',
        description='折汞切流水位验收：八路写入贯穿正切/热重载/回切，独立复算中途水位。')
    parser.add_argument('--api', default=None,
                        help='线上入口基址，默认取 MF_API，再默认 http://api:8080')
    parser.add_argument('--writers', type=int, default=8, choices=range(2, 13),
                        help='并发写入通道数（默认 8）')
    parser.add_argument('--max-seconds', type=float, default=45.0,
                        help='单轮检查硬预算秒数（默认 45）')
    parser.add_argument('--input', type=Path, default=None,
                        help='离线复判一份验收 bundle 或 --out 报告（不访问网络）')
    parser.add_argument('--selftest', action='store_true',
                        help='用内置可控场景验证通过/读改错/缺并发三种退出结果')
    parser.add_argument('--emit-fixtures', type=Path, default=None,
                        help='把四套可控验收输入 JSON 写到指定目录')
    parser.add_argument('--out', type=Path, default=None,
                        help='把 {bundle, verdict} 完整报告写入该 JSON 文件')
    parser.add_argument('--bundle', type=Path, default=None,
                        help='仅把原始验收 bundle 写入该 JSON 文件（便于 --input 复判）')
    args = parser.parse_args(argv)

    if args.selftest:
        ok, lines = self_test()
        print('\n'.join(lines))
        return EXIT_PASS if ok else EXIT_ERROR

    if args.emit_fixtures:
        written = emit_fixtures(args.emit_fixtures)
        for path in written:
            print(f'fixture written: {path}')
        return EXIT_PASS

    if args.input is not None:
        try:
            bundle = _load_input(args.input)
        except (OSError, json.JSONDecodeError) as exc:
            print(f'无法读取验收输入 {args.input}: {exc}', file=sys.stderr)
            return EXIT_ERROR
        verdict = evaluate_bundle(bundle)
        print(render_report(bundle, verdict))
        print(compact_line(verdict))
        if args.out:
            _write_json(args.out, dict(bundle=bundle, verdict=verdict))
        return verdict['exit_code']

    # 现场运行
    try:
        bundle = run_live(api_base=args.api, writers=args.writers,
                          max_seconds=args.max_seconds)
    except AcceptanceError as exc:
        print(f'[acceptance] 现场验收无法产出判定: {exc}', file=sys.stderr)
        return EXIT_ERROR
    except (TimeoutError, OSError) as exc:
        print(f'[acceptance] 现场验收超时或 I/O 失败: {type(exc).__name__}: {exc}',
              file=sys.stderr)
        return EXIT_ERROR
    except KeyboardInterrupt:
        print('[acceptance] 被中断', file=sys.stderr)
        return EXIT_ERROR

    verdict = evaluate_bundle(bundle)
    print(render_report(bundle, verdict))
    print(compact_line(verdict))
    if args.out:
        _write_json(args.out, dict(bundle=bundle, verdict=verdict))
    if args.bundle:
        _write_json(args.bundle, bundle)
    if verdict.get('duration_seconds') and verdict['duration_seconds'] > args.max_seconds + 1.0:
        print(f'[acceptance] 警告: 用时 {verdict["duration_seconds"]:.1f}s 超过预算 '
              f'{args.max_seconds:.0f}s', file=sys.stderr)
    return verdict['exit_code']


if __name__ == '__main__':
    raise SystemExit(main())
