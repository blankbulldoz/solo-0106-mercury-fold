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

### 值班排查：业务扣减还是已发出未应用

「某分钟桶少了一笔」的现场排查入口。八路写入全程不停，一次演练依次建立三段现场：

```sh
./exercise/triage.sh
docker compose run --rm -T --no-deps -v "$PWD/evidence:/evidence" load \
    python -m exercise.triage --writers 8 --out /evidence/triage.json
```

- `control`：只有合法的负值更正、跨分钟迁移和撤回，全部被正常应用。
- `lag`：先暂缓应用，再提交同样的更正；发放线追平而应用线落后，复现「少一笔」。
- `recovery`：放开暂缓，等滚算追平且欠账回到凭据允许范围，重新核验并换接。

每个现场都在「触发 → 证据取齐」15 秒预算内，用同水位的两侧查询、相邻两个分钟桶、`POST /v1/proofs` 和两侧原始行证明判断。证据写到 `evidence/triage.json`，含逐次调用的状态码与起止时刻、背景水位采样、客户端回执。加 `--restart`（或容器外的 `exercise/restart-gate.sh`）可在应用落后窗口内重启发放与滚算，验证重启不会替应用线补课。详见 `PROJECT_SPEC.md` 的「现场排查」一节。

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

修订示例使用 `{"sample":"probe-7","token":"probe-7.0","expect":0,"area":"estuary","second":1767225659,"units":11}`。把同一采样改到下一分钟可提交 `{"sample":"probe-7","token":"probe-7.1","expect":1,"area":"estuary","second":1767225660,"units":-4}`。

201 是首次持久回执，200 可表示重投同一回执。409 按 `code` 区分业务冲突与控制冲突。425 表示所选目标的水位暂未可读，响应附可读及所需水位。读取同一回执线可用于复算。服务本身可重新启动，暂缓应用属于持久控制状态。

## 结构

`fold` 拥有接收、聚合、投递和控制协议。`sql` 分别定义两侧持久化契约。`web` 是浏览器值班台。`exercise` 是生产演练入口。自动化测试套件延后，当前验证使用独立容器运行正常和业务边界流程。完整规则见 `PROJECT_SPEC.md`。
