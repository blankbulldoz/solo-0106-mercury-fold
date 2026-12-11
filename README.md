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

合并能力的本地全流程核对（无容器时用内存演练台，跑的仍是 `fold` 真实模块）见 `tooling/memharness/`：`merge_drill.py` 在八路背景写入下完成至少十二次合并（同桶、跨桶/跨区、撤回式、链式与竞争拒绝），校验水位原子性、副号冻结、原请求重发、正切/回切后的合并身份与历史桶，并给出普通首写 P99；`concurrency_check.py` 核对同令牌并发只发一笔回执、竞争合并整笔拒绝；`baseline_check.py` 回归既有修订与读源流程。

第一个命令展示重投、冲突、跨分钟修订、撤回、候选欠账、消费重投和追平后核验。第二个命令从独立负载容器执行并发初次写入、幂等重投、双向换接和热重载。输出确认数、客户端写入 P99、重叠统计、在途读的前后代次、最终双侧桶及不同类别的写入异常。若要保留完整的客户端开始/结束时刻和回执，将本地目录挂到负载容器并传入容器内的 `--trace` 路径。演练产生持久的合成数据，`docker compose down` 保留命名卷。并发演练会暂时修改配置、递增读路代次并换回启动时读源，宜单独运行。

## JSON 接口

| 方法和路径 | 使用方式 |
| --- | --- |
| `POST /v1/revisions` | `sample`、`token`、`expect`、`area`、UTC Unix 秒 `second` 和有符号 `units`。空单位值表示撤回。成功返回 `seq`、`rev` 和 `replay`。 |
| `POST /v1/merges` | 合并重复采样：`primary`、`secondary`、两边核对过的 `primary_rev`/`secondary_rev`、主号最后保留的 `area`/`second`/`units` 与幂等 `token`。 |
| `GET /v1/revisions` | 按 `after` 回执线、`limit`（1–200）和可选 `sample` 查修订。 |
| `GET /v1/merges` | 按 `after` 回执线、`limit`（1–200）和可选 `sample`（匹配主号或副号）查合并。 |
| `GET /v1/buckets` | 整分钟 Unix 秒 `start` 和 `end`，区间最多一天。可传 `area`、固定水位 `at` 或最低水位 `minimum`。 |
| `GET /v1/inspect` | 与聚合查询相同的参数，另传 `lane=journal` 或 `lane=rollup` 以直接核验。 |
| `GET /v1/panel` | 当前路由、设置、两侧水位、最近核验和操作记录。 |
| `POST /v1/proofs` | 可传 `at`，省略时核对原始账当前水位。返回 `passed`、状态和凭据号。 |
| `POST /v1/route` | 提供期望 `epoch`、凭据 `certificate` 及目标 `lane`。 |
| `POST /v1/reload` | 提供当前 `edition`，以及需要更新的 `hold`、`max_lag`（0–32）或 `query_delay_ms`（0–500）。 |

修订示例使用 `{"sample":"probe-7","token":"probe-7.0","expect":0,"area":"estuary","second":1767225659,"units":11}`。把同一采样改到下一分钟可提交 `{"sample":"probe-7","token":"probe-7.1","expect":1,"area":"estuary","second":1767225660,"units":-4}`。

201 是首次持久回执，200 可表示重投同一回执。409 按 `code` 区分业务冲突与控制冲突。425 表示所选目标的水位暂未可读，响应附可读及所需水位。读取同一回执线可用于复算。服务本身可重新启动，暂缓应用属于持久控制状态。

### 合并重复采样

同一只探头用了两个采样号时，值班员走 `POST /v1/merges`，而不是手动「撤回副号、更正主号」两步。请求给出主号、副号、两边核对过的修订号，以及主号最后应保留的读数（可落到另一区或下一分钟，留空单位等于合并同时撤回主号）：

```json
{"token":"probe-7.merge.1","primary":"probe-7","secondary":"probe-7b",
 "primary_rev":3,"secondary_rev":2,"area":"estuary","second":1767225660,"units":7}
```

合并本身占一个全局接收号，与修订共用同一条回执链和水位。语义保证：

- 主号在合并水位改记为保留读数，副号整体退出有效样本集合；桶变化是「撤主号旧值、撤副号旧值、登记主号新值」的一次原子净变化，任意回执水位只能读到合并前或合并后的完整结果。
- 主号或副号在核对之后被其他操作员先改过（修订号不符），整次合并以 `stale_revision` 拒绝，不发号、不留半状态；已被并入的号码再当副号返回 `sample_frozen`。
- 副号从合并水位起停止接收新修订（新写入返回 `sample_frozen`），此前签发的修订回执仍可按原令牌重发取回，合并请求用同令牌重发也取回同一份合并回执。
- 主号不冻结，可继续接收修订，也可以作为主号再吸收其他副号（链式合并）。


## 结构

`fold` 拥有接收、聚合、投递和控制协议。`sql` 分别定义两侧持久化契约。`web` 是浏览器值班台。`exercise` 是生产演练入口。自动化测试套件延后，当前验证使用独立容器运行正常和业务边界流程。完整规则见 `PROJECT_SPEC.md`。
