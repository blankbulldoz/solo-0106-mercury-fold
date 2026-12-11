# 折汞 · 聚合读源工作台

遥测样本跨分钟更正时，旧桶需要扣回，目标桶需要加上。折汞提供两套读源，以持续写入期间的同水位核验支持在线换接。

## 启动和演练

准备 Docker Engine 和 Compose。首次构建需要本地缓存或访问 Docker 镜像及 Python 依赖源。

```sh
docker compose up -d --build --wait api publisher calculator
```

打开 `http://127.0.0.1:18106`。可通过 `MF_PORT` 更换宿主端口。首次使用可点「填入演示采样」再写入，随后用默认 UTC 时段查询。值班员可以核对共同水位、换接读源、设置调试延时或暂缓滚算应用。

```sh
docker compose run --rm -T --no-deps load python -m exercise.probes
docker compose run --rm -T --no-deps load python -m exercise.run --writers 8
```

第一个命令展示重投、冲突、跨分钟修订、撤回、候选欠账、消费重投和追平后核验。第二个命令从独立负载容器执行并发初次写入、幂等重投、双向换接和热重载。输出确认数、客户端写入 P99、重叠统计、在途读的前后代次、最终双侧桶及不同类别的写入异常。若要保留完整的客户端开始/结束时刻和回执，将本地目录挂到负载容器并传入容器内的 `--trace` 路径。演练产生持久的合成数据，`docker compose down` 保留命名卷。并发演练会暂时修改配置、递增读路代次并换回启动时读源，宜单独运行。

## JSON 接口

| 方法和路径 | 使用方式 |
| --- | --- |
| `POST /v1/revisions` | `sample`、`token`、`expect`、`area`、UTC Unix 秒 `second` 和有符号 `units`。空单位值表示撤回。成功返回 `seq`、`rev` 和 `replay`。 |
| `GET /v1/revisions` | 按 `after` 回执线、`limit`（1–200）和可选 `sample` 查修订。 |
| `GET /v1/buckets` | 整分钟 Unix 秒 `start` 和 `end`，区间最多一天。可传 `area`、固定水位 `at` 或最低水位 `minimum`。 |
| `GET /v1/inspect` | 与聚合查询相同的参数，另传 `lane=journal` 或 `lane=rollup` 以直接核验。 |
| `GET /v1/panel` | 当前路由、设置、两侧水位、最近核验和操作记录。 |
| `POST /v1/proofs` | 可传 `at`，省略时核对原始账当前水位。返回 `passed`、状态和凭据号。 |
| `POST /v1/route` | 提供期望 `epoch`、凭据 `certificate` 及目标 `lane`。 |
| `POST /v1/reload` | 提供当前 `edition`，以及需要更新的 `hold`、`max_lag`（0–32）或 `query_delay_ms`（0–500）。 |
| `GET /v1/reclaim` | 不改动任何数据：返回当前流内分类范围（安全可删 / 已发未应用 / 身份待核）、两侧进度和最近一次回收结果。 |
| `GET /v1/reclaim/preview` | 值班预览：返回可回收范围并冻结一张确认计划，响应含 `confirm_token`、`scope` 与 `fingerprint`。 |
| `POST /v1/reclaim` | 传 `{"confirm_token":"rp-…"}` 按预览冻结范围执行；传 `{}` 则当场预览并回收当前安全范围。重复同一令牌返回原结果（`idempotent:true`）。 |
| `GET /v1/reclaim/result/<token>` | 回看某次回收计划的冻结范围、完整实际删除 ID 清单与结果。 |

修订示例使用 `{"sample":"probe-7","token":"probe-7.0","expect":0,"area":"estuary","second":1767225659,"units":11}`。把同一采样改到下一分钟可提交 `{"sample":"probe-7","token":"probe-7.1","expect":1,"area":"estuary","second":1767225660,"units":-4}`。

201 是首次持久回执，200 可表示重投同一回执。409 按 `code` 区分业务冲突与控制冲突。425 表示所选目标的水位暂未可读，响应附可读及所需水位。读取同一回执线可用于复算。服务本身可重新启动，暂缓应用属于持久控制状态。

## 在线回收：Redis 修订流的值班维护

`mercury:revisions:v1` 里的修订消息在两侧都落账后即完成使命，但发布流按约定持续保留。`fold/reclaim.py` 把「已消费段安全回收」做成两步维护操作，工作台右侧「积压回收 · 修订流」面板与 `python -m fold.reclaim` 命令等价。

**什么消息才允许删。** 一条流消息必须同时满足：事件可解析且带 `seq`/`digest`；原始账 `revisions` 有同一序号且回执链摘要一致；滚算账 `application` 有同一序号且摘要一致（即已按顺序持久应用，桶步进与消费位置已提交）。预览把流内条目分成三类：`safe_entries`（两侧身份一致、可回收，含旧序号的重投条目）、`pending_entries`（已发出但滚算未到水位，必须保留）、`unconfirmed_entries`（解析失败或身份对不上，永不自动删除）。安全边界 `boundary_seq` 取滚算应用水位。

**值班流程（先看范围，再确认）。**

```sh
# 1) 预览当前可回收范围并取得确认令牌（不删除）
docker compose run --rm -T --no-deps load python -m fold.reclaim preview
# 也可以直接在本机用项目 venv：
#   /tmp/mercuryfold-runtime/venv/bin/python -m fold.reclaim preview

# 2) 按预览冻结的范围执行（令牌来自上一步的 confirm_token）
docker compose run --rm -T --no-deps load python -m fold.reclaim run --token rp-xxxxxxxx
# 不带 --token：当场预览并回收“当前”安全范围，适合例行维护
docker compose run --rm -T --no-deps load python -m fold.reclaim run
# 直接运行 `python -m fold.reclaim`（无子命令）等价于上面的 run；重复执行安全。
```

HTTP 等价流程：`GET /v1/reclaim/preview` 看到 `scope`、`progress` 与 `confirm_token`；值班核对后 `POST /v1/reclaim`，请求体 `{"confirm_token":"rp-…"}`。工作台点「预览可回收范围」后点「确认回收」。

**确认与执行之间进度变化怎么办。** 预览时把授权的精确流 ID 集合、`boundary_seq` 与指纹冻结进原始账 `reclaim_plans`。执行时只删除该计划授权的 ID，并在删除前逐条重新读取两侧身份、再次确认序号不越出冻结边界；预览之后新写入或新应用的消息即使已经安全，也不在本计划内，留给下一次回收。删除按精确 Redis ID 批量 `XDEL`（不是按水位 `XTRIM`），每条删除都有计数；删除后再扫一次流，以实际剩余为准生成 `removed_ids`、`actual_range` 和各类剩余计数。结果同时写入 `reclaim_plans.result`、值班记录 `operators`（kind=`reclaim`，出现在 `GET /v1/panel` 的 `timeline` 与 `reclaim` 字段、工作台值班记录里）。

**重复运行安全。** 同一 `confirm_token` 再次执行直接返回首次结果并带 `idempotent:true`，不会二次删除；不带令牌重复运行 `run` 时，已无可删消息会返回 `outcome:"nothing_to_reclaim"`、`deleted_entries:0`、退出码 0。`XDEL` 对已不存在的 ID 返回 0，因此中断后用同一令牌重试也是安全的。回收只删 Redis 流条目，不动两台数据库；滚算进程的消费游标即使指向被删 ID，`XREAD` 仍从其后的条目继续，重启滚算进程后可正常追平。

**无法确认进度时值班员看到什么。** 若任一台 PostgreSQL 不可达、滚算游标/两侧身份依据读不出、或 Redis 流无法扫描，回收在任何删除之前中止，命令输出（stdout 的 JSON，退出码 2）与 HTTP 响应（`409`）为：

```json
{
  "code": "reclaim_progress_unconfirmed",
  "outcome": "progress_unconfirmed",
  "command_result": "not_reclaimed",
  "stage": "databases",
  "message": "无法读取两侧持久化进度（原始账/滚算账），不能确认可回收范围。 本次未删除任何消息。",
  "advice": "值班处置：确认两台 PostgreSQL（journal/rollup）与 Redis 总线 bus 可达、两侧水位与消费位置可读后，重新调用预览并确认回收；重复运行预览不会删除消息。"
}
```

工作台顶部通告会显示同一含义的中文错误（`reclaim_progress_unconfirmed`），回收结果区不产生删除记录。删除阶段若总线中断，返回 `503 reclaim_execution_interrupted`（`outcome:"retryable"`），可能已删部分安全消息，用同一令牌重试即可收敛。

**验收剧本。** `exercise/reclaim_accept.py` 按本任务的验收口径端到端自检：备 640 条已应用消息 → 暂缓滚算并留 48 条已发未应用 → 八路持续写入中预览并回收（断言删除 ≥90% 已确认可删、暂停待处理 ID 全保留、首写 P99 ≤350 ms）→ 同令牌重放 → 恢复并重启滚算进程 → 逐条核对全部已回执序号的两侧 digest/token 与共同水位冻结桶 → CLI 重复运行 → 冻结范围跨越应用进度推进 → 制造不可达依赖核对零删除结果。

```sh
docker compose run --rm -T --no-deps load python -m exercise.reclaim_accept --spawn-all
# 对接已在运行的 api（MF_API）时去掉 --spawn-all；本机 venv：
/tmp/mercuryfold-runtime/venv/bin/python -m exercise.reclaim_accept --spawn-all --report /tmp/reclaim-evidence.json
```

最近一次在隔离演练环境用 `exercise/reclaim_accept.py --spawn-all` 的实测（29 项断言全部通过）：先备 640 条已应用消息，暂停后留下 48 条已发未应用；八路持续写入期间预览到 640 条安全可删、247 条待应用，一次回收删除 640 条（100%，约 37 ms），暂停时的 48 个待处理流 ID 全部保留；同令牌重放返回幂等结果。恢复并重启滚算进程后，4336 个序号的两侧 digest/token 逐条一致，共同水位核验通过且两侧冻结桶与逐笔复算 690 行逐行相等；八路 478 次写入中 121 次普通首写 P99 约 25 ms。CLI 重复运行第二次返回 `nothing_to_reclaim`；跨确认后应用进度推进的冻结范围测试精确删除预览的 120 条、保留新增 40 条；不可达滚算库时命令以退出码 2 输出 `reclaim_progress_unconfirmed` 且零删除。

## 结构

`fold` 拥有接收、聚合、投递、控制协议与 `fold/reclaim.py` 已消费流段的两步安全回收（预览冻结计划、确认后按范围 XDEL 并留审计）。`sql` 分别定义两侧持久化契约（`journal.sql` 含 `reclaim_plans` 计划与回收审计）。`web` 是浏览器值班台（回收面板在 `web/reclaim.js`）。`exercise` 是生产演练入口，`exercise/reclaim_accept.py` 是回收验收剧本。自动化测试套件延后，当前验证使用独立容器运行正常和业务边界流程。完整规则见 `PROJECT_SPEC.md`。
