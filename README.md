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

同一个分钟桶里只有 `n` 和 `total` 相同并不说明分布相同：一侧可能全是小读数，另一侧的正负波动刚好抵消。因此每个桶另附中位数 `median`（p50）和 `p95`，都按单位值升序取第 `ceil(p×n)` 项，重复值各算一项，零值算一项，负值按原顺序参与排序；空桶不返回条目，单值桶两者都等于该值。两个读源在同一水位给出同样的四个数字，核对凭据也比较它们。

```sh
docker compose run --rm -T --no-deps load python -m exercise.quantiles
```

该验收脚本在一桶内写入 500 个有效样本和 46 次更正，覆盖同值两条只撤一条、由正改负、零值改正、迁到下一分钟以及整桶撤空；每个检查点都用逐条回执独立复算并在两侧比对同一水位，随后回查较早水位确认原来的分位数与条数仍可复算，最后从修订历史重建同样结果。并发演练会在八路写入期间从原始账切到滚算账再切回，并在同水位核对两侧分位数与单桶读 P95。

`docker compose run` 的第一个命令展示重投、冲突、跨分钟修订、撤回、候选欠账、消费重投和追平后核验。第二个命令从独立负载容器执行并发初次写入、幂等重投、双向换接和热重载。输出确认数、客户端写入 P99、重叠统计、在途读的前后代次、最终双侧桶及不同类别的写入异常。若要保留完整的客户端开始/结束时刻和回执，将本地目录挂到负载容器并传入容器内的 `--trace` 路径。演练产生持久的合成数据，`docker compose down` 保留命名卷。并发演练会暂时修改配置、递增读路代次并换回启动时读源，宜单独运行。演练末尾对同一水位分别直读两侧，核对分位数一致，并报告单桶读与首次写入的时延。

## JSON 接口

| 方法和路径 | 使用方式 |
| --- | --- |
| `POST /v1/revisions` | `sample`、`token`、`expect`、`area`、UTC Unix 秒 `second` 和有符号 `units`。空单位值表示撤回。成功返回 `seq`、`rev` 和 `replay`。 |
| `GET /v1/revisions` | 按 `after` 回执线、`limit`（1–200）和可选 `sample` 查修订。 |
| `GET /v1/buckets` | 整分钟 Unix 秒 `start` 和 `end`，区间最多一天。可传 `area`、固定水位 `at` 或最低水位 `minimum`。每桶返回 `n`、`total`、`median` 和 `p95`。 |
| `GET /v1/inspect` | 与聚合查询相同的参数，另传 `lane=journal` 或 `lane=rollup` 以直接核验。 |
| `GET /v1/panel` | 当前路由、设置、两侧水位、最近核验和操作记录。 |
| `POST /v1/proofs` | 可传 `at`，省略时核对原始账当前水位。返回 `passed`、状态和凭据号。 |
| `POST /v1/route` | 提供期望 `epoch`、凭据 `certificate` 及目标 `lane`。 |
| `POST /v1/reload` | 提供当前 `edition`，以及需要更新的 `hold`、`max_lag`（0–32）或 `query_delay_ms`（0–500）。 |

修订示例使用 `{"sample":"probe-7","token":"probe-7.0","expect":0,"area":"estuary","second":1767225659,"units":11}`。把同一采样改到下一分钟可提交 `{"sample":"probe-7","token":"probe-7.1","expect":1,"area":"estuary","second":1767225660,"units":-4}`。

201 是首次持久回执，200 可表示重投同一回执。409 按 `code` 区分业务冲突与控制冲突。425 表示所选目标的水位暂未可读，响应附可读及所需水位。读取同一回执线可用于复算。服务本身可重新启动，暂缓应用属于持久控制状态。

## 结构

`fold` 拥有接收、聚合、投递和控制协议。`sql` 分别定义两侧持久化契约。`web` 是浏览器值班台。`exercise` 是生产演练入口。自动化测试套件延后，当前验证使用独立容器运行正常和业务边界流程。完整规则见 `PROJECT_SPEC.md`。
