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
docker compose run --rm -T --no-deps load python -m exercise.wait_drill
```

第一个命令展示重投、冲突、跨分钟修订、撤回、候选欠账、消费重投和追平后核验。第二个命令从独立负载容器执行并发初次写入、幂等重投、双向换接和热重载。输出确认数、客户端写入 P99、重叠统计、在途读的前后代次、最终双侧桶及不同类别的写入异常。若要保留完整的客户端开始/结束时刻和回执，将本地目录挂到负载容器并传入容器内的 `--trace` 路径。演练产生持久的合成数据，`docker compose down` 保留命名卷。并发演练会暂时修改配置、递增读路代次并换回启动时读源，宜单独运行。

第三个命令是待水位长查询的限定演练：八路持续写入时以 6 ms 间隔发出 24 个可重叠的 `wait_ms=250` 查询（发送跨度 138 ms），前 12 个恢复批在滚算解除暂缓后于预算内追到各自回执水位，后 12 个超时批始终面对暂停线并以 425 结束。脚本另覆盖波次中热重载设置、已可读查询即时返回、调用方提前断开（经 `/v1/panel` 的 `waits` 计数确认清理），以及横跨正切/回切与改设置的在途钉选，最后复算两侧桶并恢复启动状态。门槛为超时批客户端 P95 ≤ 350 ms、普通首写 P99 ≤ 350 ms；`--trace` 保存完整 JSON 证据，任一核验失败返回非零码。`python -m exercise.wait` 是同一入口的短别名。

## JSON 接口

| 方法和路径 | 使用方式 |
| --- | --- |
| `POST /v1/revisions` | `sample`、`token`、`expect`、`area`、UTC Unix 秒 `second` 和有符号 `units`。空单位值表示撤回。成功返回 `seq`、`rev` 和 `replay`。 |
| `GET /v1/revisions` | 按 `after` 回执线、`limit`（1–200）和可选 `sample` 查修订。 |
| `GET /v1/buckets` | 整分钟 Unix 秒 `start` 和 `end`，区间最多一天。可传 `area`、固定水位 `at`、最低水位 `minimum`，以及等待预算 `wait_ms`（0–10000 毫秒，默认 0 即时返回；`wait`、`timeout_ms` 为别名）。 |
| `GET /v1/inspect` | 与聚合查询相同的参数（含 `wait_ms`），另传 `lane=journal` 或 `lane=rollup` 以直接核验。 |
| `GET /v1/panel` | 当前路由、设置、两侧水位、最近核验、操作记录和 `waits` 长查询计数（在途、兑现、超时、断开取消）。 |
| `POST /v1/proofs` | 可传 `at`，省略时核对原始账当前水位。返回 `passed`、状态和凭据号。 |
| `POST /v1/route` | 提供期望 `epoch`、凭据 `certificate` 及目标 `lane`。 |
| `POST /v1/reload` | 提供当前 `edition`，以及需要更新的 `hold`、`max_lag`（0–32）或 `query_delay_ms`（0–500）。 |

修订示例使用 `{"sample":"probe-7","token":"probe-7.0","expect":0,"area":"estuary","second":1767225659,"units":11}`。把同一采样改到下一分钟可提交 `{"sample":"probe-7","token":"probe-7.1","expect":1,"area":"estuary","second":1767225660,"units":-4}`。

201 是首次持久回执，200 可表示重投同一回执。409 按 `code` 区分业务冲突与控制冲突。425 表示所选目标的水位暂未可读，响应附可读及所需水位。读取同一回执线可用于复算。服务本身可重新启动，暂缓应用属于持久控制状态。

`wait_ms` 长查询把一次刷新变成一次带预算的等待：接单时快照选中读路的 `lane/epoch/edition/query_delay_ms` 与目标水位，随后按 5 ms 节奏轮询该读路的持久水位；预算内追到目标就按接单时的水位和设置出报表（响应含 `waited_ms`），到点仍缺数据则返回 425，带上观察到的 `water`、`required`、接单身份和 `timed_out=true`。等候期间的正切、回切或热重载都不会用另一份报表替代本次查询；调用方提前断开时等待立即取消。不传 `wait_ms` 或传 0 时保持“水位未到立即 425”的旧行为。浏览器查询表单的「等待水位（毫秒）」即对应此参数。

## 结构

`fold` 拥有接收、聚合、投递和控制协议。`sql` 分别定义两侧持久化契约。`web` 是浏览器值班台。`exercise` 是生产演练入口。自动化测试套件延后，当前验证使用独立容器运行正常和业务边界流程。完整规则见 `PROJECT_SPEC.md`。
