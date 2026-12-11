#!/bin/bash
# 宿主机侧的重启配合脚本，供 exercise.triage --restart-gate 使用。
#
# 演练在「应用落后」窗口写出 $GATE/restart-gate.json。本脚本检测到该文件后
# 在宿主机执行重启，再把带时间的回执写回 $GATE/restart-ack.json，演练据此
# 继续取证。默认只重启发放与滚算两个进程，保持接单进程不停、写入回执不断。
#
# 用法：
#   ./exercise/restart-gate.sh /evidence/gate &
#   docker compose run --rm -T --no-deps -v "$PWD/evidence:/evidence" load \
#       python -m exercise.triage --writers 8 --restart-gate /evidence/gate \
#       --out /evidence/triage.json
#
# 若确实要验证「重启整套服务」，把 RESTART_CMD 设为
#   'docker compose restart api publisher calculator'
# 这会中断在途写入，演练的 first_write_errors_zero 检查会如实失败。

set -euo pipefail
GATE=${1:?用法: restart-gate.sh <gate 目录>}
RESTART_CMD=${RESTART_CMD:-'docker compose restart publisher calculator'}
TIMEOUT_S=${TIMEOUT_S:-120}
mkdir -p "$GATE"
rm -f "$GATE/restart-ack.json"

for _ in $(seq 1 $((TIMEOUT_S * 10))); do
  if [ -f "$GATE/restart-gate.json" ]; then
    requested_at=$(date -u +%Y-%m-%dT%H:%M:%S.%3NZ)
    sleep 0.2
    begin=$(date +%s.%N)
    bash -c "$RESTART_CMD" > "$GATE/restart.log" 2>&1
    finish=$(date +%s.%N)
    python3 - "$GATE/restart-ack.json" "$requested_at" "$begin" "$finish" "$RESTART_CMD" <<'PY'
import json, sys, datetime
path, requested, begin, finish, command = sys.argv[1:6]
def stamp(value):
    return datetime.datetime.fromtimestamp(float(value), datetime.timezone.utc).isoformat(timespec='milliseconds')
json.dump(dict(tag='external', requested_at=requested, began_at=stamp(begin), ended_at=stamp(finish),
               command=command), open(path, 'w'), ensure_ascii=False)
PY
    echo "restarted: $RESTART_CMD"
    exit 0
  fi
  sleep 0.1
done
echo '未在窗口内看到 restart-gate.json' >&2
exit 1
