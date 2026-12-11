# 值班排查记录：某分钟桶少了一笔

- 演练编号：`9eabbd40`
- 主证据：`docs/evidence/triage-raw.json`（完整原始调用与水位采样）、`docs/evidence/summary.json`（压缩视图）
- 复跑产物：演练时 `exercise.triage` 写到容器内 `/evidence/triage.json`；本文件的 `summary.json` 是从该原始文件抽取的关键字段
- 结论：**本次不是业务分歧，而是「已发出、未应用」的欠账。应继续等滚算追平并重新核验，不要重启整套服务；追平后按正常切流流程换接。**
- 证据取齐耗时：control 0.109 s、lag 0.122 s、recovery 0.573 s（预算 15 s）。
- 写入契约：8 路持续写入共确认 364 条，首次写入错误 0，客户端 P99 22.2 ms（上限 350 ms）。

## 1. 结论与判断依据

原始现象是某分钟桶少了一笔；现场还提交过负值更正，并把一个样本从秒 59 挪到秒 60。这两类输入在「原始账」里都已生效，但「滚算账」是否已经应用是另一回事。

| 信号 | 只含合法扣减（control） | 已发出未应用（lag） | 恢复后（recovery） |
| --- | --- | --- | --- |
| `source / sent / rollup` 水位 | 448 / 447 / 444 | 533 / 528 / **469** | 629 / 625 / 601 |
| 同触发水位的两侧查询 | 一致（`at=436`） | rollup **425 water_pending**（`at=525`） | 一致（`at=525`） |
| 同已应用水位的两侧查询 | 一致 | **一致**（`n=3, total=24`） | 一致 |
| `POST /v1/proofs` | `passed=true, match` | **`passed=false, pending`** | `passed=true, match` |
| 用该凭据换接 | 200，换到 rollup | **409 certificate_required** | 200，换回 journal |
| 触发修订是否进 `application` | 7/7 | **0/4（发布流里 4/4 都在）** | 7/7 |
| 当前读路的默认查询 | 两条桶齐全 | **只剩旧桶（少了一笔）** | 两条桶齐全 |

关键区分点：

1. `sent_water` 已追平 `source_water`（528 vs 533，差值来自仍在写入），说明修订已被持久化并已发到消息流，问题不在接单或发放。
2. `rollup_water` 停在 469，触发水位是 525；`at=525` 的滚算查询按契约返回 425，并附可读水位 469。这是「候选未到线」，不是「两侧结果不同」。
3. 在「已应用水位 469」上，原始账与滚算账返回完全相同的桶 `n=3, total=24`。若是业务分歧，这里也应不一致；一致说明差异只来自应用线落后。
4. `POST /v1/proofs {at:525}` 返回 `pending`，用它换接被 409 `certificate_required` 拒绝。协议本身不允许在这种状态下切流。

所以：**继续核对更正没有必要（更正已在原始账生效）、重启没有必要（见第 3 节）、应当等滚算追平后重新取证再切流。**

## 2. 已正确应用的业务扣减（control 对照）

对照现场只含合法扣减，没有暂缓：

- `stay-…-ctl`：12 → -3（负值更正，留在原分钟）。
- `move-…-ctl`：秒 59 的 7 → -2，随后从秒 59 移到秒 60 的 -2。
- `gone-…-ctl`：秒 59 的 5 → 撤回。

结果（`/v1/inspect`，`at=436`，相邻两个分钟桶）：

| 读源 | 秒 59 所在桶（1767225600） | 秒 60 所在桶（1767225660） |
| --- | --- | --- |
| journal | `n=1, total=-3` | `n=1, total=-2` |
| rollup | `n=1, total=-3` | `n=1, total=-2` |

两侧一致，与原始账最后一版独立复算一致，`proof` 为 `match`，7 条修订全部进入 `application`。这种「少了一笔」是**已经正确应用的业务扣减**，处置是继续按业务核对更正，不需要等滚算、也不需要改读路。

**相同表象下哪些信号会不同**：两种现场的「默认查询」都表现为目标桶少一笔；但对照现场 `rollup_water` 已越过触发水位、同水位两侧一致、`proof` 为 `match`、换接 200 成功；欠账现场 `rollup_water` 落后、同触发水位 rollup 返回 425、`proof` 为 `pending`、换接 409 被拒。差异全部落在「水位与核验」上，而不是桶本身。

## 3. 重启整套服务不会补课（对照）

在 lag 窗口内通过 `--restart-gate` 让宿主机重启整套服务（api+publisher+calculator），
证据见 `docs/evidence/summary.json` 的 `full_restart_contrast`：

- 重启后 `rollup_water` 变化为 **0**，应用线不会因重启而前进；暂缓状态仍为 `hold=true`（持久控制状态）。
- 完整栈重启切断在途请求：8 路持续写入中出现 **22 次首次写入错误**。

因此「发放水位已到最新」不是重启的理由：重启既不推进应用线，又会打断在途写入的回执。

## 4. 恢复与回到切流流程

放开暂缓后，滚算容器按 Redis Stream 顺序继续消费。背景线程每 100 ms 采样一次（时间均为 UTC）：

| 时刻 | source | sent | applied | 欠账 | 说明 |
| --- | --- | --- | --- | --- | --- |
| 07:44:42.626 | 475 | 468 | 469 | 6 | 进入暂缓 |
| 07:44:43.039 | 550 | 541 | 482 | 68 | lag 现场取证 |
| 07:44:43.659 | 653 | 652 | 638 | 15 | 放开暂缓后追平 |
| 07:44:43.966 | 705 | 702 | 698 | 7 | 回到稳态 |

恢复判据（缺一不可）：

1. `rollup_water >= 触发水位`，且 `source_water - rollup_water <= max_lag`（本演练 32）。
2. `POST /v1/proofs {at: <触发水位>}` 从 `pending` 变为 `match`。
3. 同水位两侧桶一致，且与原始账最后一版独立复算一致；当前读路的默认查询也补齐。
4. 用新凭据 `POST /v1/route` 成功（本次 200），读路代次递增。

本次放开暂缓后 **0.53 s** 满足以上条件并换接成功。与 `lag` 场景的触发修订
`516/518/522/525` 对应，恢复后 `application` 里补齐为 7 条。

## 5. 值班员核实清单

1. `GET /v1/panel`：`sent` 追平 `source` 而 `rollup` 落后 → 已发出未应用。
2. `GET /v1/inspect?lane=journal&at=<water>` 与 `lane=rollup&at=<water>`：rollup 返回 425 说明未到线。
3. `GET /v1/inspect?lane=journal&at=<rollup_water>` 与 `lane=rollup&at=<rollup_water>`：仍一致说明只是欠账。
4. `POST /v1/proofs`：`passed=false` 且 `status=pending` 说明候选未到线，不是对比失败。
5. `POST /v1/route`：pending 凭据会被 409 `certificate_required` 拒绝，不要绕过。
6. 恢复后重取 proof，`pending → match`、两侧桶一致，再按正常切流流程换接。

## 6. 可复跑命令

容器环境（推荐）：

```sh
./exercise/triage.sh                 # 三段现场
./exercise/triage.sh --restart       # 在 lag 窗口重启 publisher+calculator，验证不补课
```

等价的 compose 调用：

```sh
docker compose up -d --build --wait api publisher calculator
mkdir -p evidence
docker compose run --rm -T --no-deps -v "$PWD/evidence:/evidence" load \
    python -m exercise.triage --writers 8 --out /evidence/triage.json
```

带宿主机重启（不需要给负载容器 Docker 套接字）：

```sh
./exercise/restart-gate.sh evidence/gate &
docker compose run --rm -T --no-deps -v "$PWD/evidence:/evidence" load \
    python -m exercise.triage --writers 8 --restart-gate /evidence/gate \
    --out /evidence/triage.json
```

退出码 0 表示全部检查通过；失败时 stdout 的 `checks` 直接给出未通过项。演练会持续写入合成数据，复跑建议在干净卷上运行（`docker compose down -v` 后重建），否则两侧全量比对会随数据量变慢。

## 7. 证据文件说明

演练输出的 `/evidence/triage.json` 顶层：

| 字段 | 内容 |
| --- | --- |
| `control` / `lag` / `recovery` | 每段现场的同水位两侧查询、相邻桶、proof、原始行、独立复算、`snapshot_seconds`、触发与取齐时刻 |
| `signals` | 三段现场可比信号对照表 |
| `verdict` | 机器生成的结论与值班清单 |
| `write` | 8 路写入的确认数、首次写入错误、P99，以及三个窗口的 before/overlapping/after |
| `volume_before` / `volume` | 演练前后的修订与桶步进数量，用于判断是否需要干净卷 |
| `fresh_process_after_write` | 写入停止后从新进程读到的两侧水位与控制状态 |
| `timeline.calls` | 每次 HTTP 调用的 label、路径、请求体、状态码、起止时刻、耗时 |
| `timeline.panel` | 背景线程每 100 ms 采样的 source/sent/applied/hold/lane |

`docs/evidence/summary.json` 把上述关键字段与重启对照压到一页；`docs/evidence/triage-raw.json`
是本次演练的完整原始 JSON。

## 8. 环境说明

当前执行环境没有 Docker 套接字（`docker` 命令不可用），因此本轮实测用同一份
`fold` / `exercise` 代码、PostgreSQL 15、Redis 7（AOF `appendfsync always`）在本地回退环境运行，
启动完全相同的三个进程（`fold.server`、`fold.publisher`、`fold.calculator`）。
容器命令与 compose 入口保持等价、未做改动；重启对照用本地重启脚本等价替代
`docker compose restart`。报告中的时间与数值来自该回退环境的真实运行，不是模拟。
