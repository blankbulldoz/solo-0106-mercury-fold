#!/usr/bin/env bash
# 折汞切流水位验收的可重复入口。
#
# 用法：
#   scripts/acceptance.sh                 # 确保 Compose 栈就绪后，在 load 容器跑八路验收
#   scripts/acceptance.sh --selftest      # 宿主机纯标准库自检三种退出结果（无需 Docker）
#   scripts/acceptance.sh --input F.json  # 宿主机离线复判一份验收输入
#   scripts/acceptance.sh --writers 8     # 透传给 exercise.acceptance 的其它参数
#
# 退出码与 python -m exercise.acceptance 一致：
#   0 基线通过；2 中途固定水位读证据不符；3 缺少并发证据；1 运行/输入错误。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if [[ "${1:-}" == "--selftest" ]]; then
  shift
  exec python3 -m exercise.acceptance --selftest "$@"
fi

if [[ "${1:-}" == "--input" || "${1:-}" == "--emit-fixtures" ]]; then
  exec python3 -m exercise.acceptance "$@"
fi

MF_PORT="${MF_PORT:-18106}"
export MF_PORT
echo "[acceptance.sh] 构建并等待 api/publisher/calculator 就绪（MF_PORT=${MF_PORT}）"
docker compose up -d --build --wait api publisher calculator
echo "[acceptance.sh] 在 load 容器执行八路水位验收"
exec docker compose run --rm -T --no-deps load \
  python -m exercise.acceptance --writers "${WRITERS:-8}" "$@"
