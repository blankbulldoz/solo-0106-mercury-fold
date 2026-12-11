#!/bin/bash
# 一键可复跑：在宿主机的 compose 环境中启动排查演练。
#
#   ./exercise/triage.sh                 # 只做三段现场，不重启
#   ./exercise/triage.sh --restart       # 在应用落后窗口重启 publisher+calculator
#
# 证据写到 ./evidence/triage.json，其中 timeline.calls / timeline.panel 是带
# 起止时刻的原始调用与水位采样。脚本可重复执行；不会 docker compose down，
# 也不会删除命名卷。

set -euo pipefail
cd "$(dirname "$0")/.."

if ! docker compose version > /dev/null 2>&1; then
  echo '需要 Docker Compose；本脚本是容器演练入口。' >&2
  exit 1
fi

restart=0
if [ "${1:-}" = '--restart' ]; then
  restart=1
  shift
fi

mkdir -p evidence/gate
docker compose up -d --build --wait api publisher calculator

if [ "$restart" = 1 ]; then
  RESTART_CMD=${RESTART_CMD:-'docker compose restart publisher calculator'} \
    ./exercise/restart-gate.sh evidence/gate > evidence/gate/watch.log 2>&1 &
  watcher=$!
  trap 'kill "$watcher" 2>/dev/null || true' EXIT
  docker compose run --rm -T --no-deps \
    -v "$PWD/evidence:/evidence" load \
    python -m exercise.triage --writers 8 --restart-gate /evidence/gate \
    --out /evidence/triage.json "$@"
else
  docker compose run --rm -T --no-deps \
    -v "$PWD/evidence:/evidence" load \
    python -m exercise.triage --writers 8 --out /evidence/triage.json "$@"
fi
