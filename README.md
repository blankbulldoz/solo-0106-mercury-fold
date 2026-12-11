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

## 切流水位验收（可重复检查）

`exercise.acceptance` 是签字前的独立验收：八路写入贯穿**正切、热重载、回切**三个窗口，每轮 45 秒内结束，并从实际回执链独立复算至少四个中途固定水位（锚点样本的秒 59 首写负值、秒 60 迁桶、秒 119 负值更正、空单位撤回），覆盖秒 59→60 的迁桶与负值撤回。一次跨操作旧读按接单时声明的水位/代次核对，三个切换窗口各自的同窗口新读也按其声明水位核对；所有读逐条与 `seq<=at` 的回执复算结果比较，**第一条不符的读会被点名并打印预期桶**，收尾一致不能抵消中途错判。每个切换观察窗保留至少一条与窗口重叠的成功首写（HTTP 201、rev=1）往返及其起止时刻与墙钟；空跑或单通道串行回放判失败。

```sh
# 一键：起栈并在 load 容器内跑八路验收（退出码即判定）
scripts/acceptance.sh
# 等价的手工命令（栈已由上面的 compose up 就绪时）
docker compose run --rm -T --no-deps load python -m exercise.acceptance --writers 8
# 保存完整证据 bundle 与判定报告，供事后复判
docker compose run --rm -T --no-deps -v "$PWD/artifacts:/artifacts" load \
  python -m exercise.acceptance --writers 8 --bundle /artifacts/bundle.json --out /artifacts/report.json
```

退出码与现场结论一一对应：

| 退出码 | 现场结论 | 含义 |
| --- | --- | --- |
| `0` | 基线通过 | 三个窗口并发首写证据完整，≥3 个（实际 4 个）中途水位及跨操作旧读全部与回执复算一致 |
| `2` | 途中固定水位的读证据被改错/拿错水位 | 报告给出第一条不符读的 id、声明水位、路径、预期桶与实际桶差异 |
| `3` | 缺少并发证据 | 空跑、单通道串行回放，或某切换窗口没有重叠的成功首写 |
| `1` | 运行/输入/预算错误 | 连不上入口、回执链不一致、超过 45s 预算等 |

失败路径用可控验收输入验证（纯标准库，宿主机直接可跑，无需 Docker 或数据库）：

```sh
python3 -m exercise.acceptance --selftest
python3 -m exercise.acceptance --emit-fixtures exercise/acceptance/fixtures
python3 -m exercise.acceptance --input exercise/acceptance/fixtures/tampered_read.json   # 退出 2
python3 -m exercise.acceptance --input exercise/acceptance/fixtures/serial_replay.json     # 退出 3
python3 -m exercise.acceptance --input exercise/acceptance/fixtures/empty_run.json         # 退出 3
python3 -m exercise.acceptance --input artifacts/report.json                              # 复判真实一轮
```

`--input` 接受现场 `--out` 写出的 `{bundle, verdict}` 报告或原始 bundle；把真实一轮的 bundle 中某条中途读桶值改错后再 `--input`，同样会以退出码 2 指出该读和预期桶。验收只新增 `exercise/acceptance/` 与 `scripts/acceptance.sh`，不改动线上入口；运行结束会尽力把读源换回开跑时的 lane、把调试延时归零，Web 值班台与既有 `exercise.run`/`exercise.probes` 入口保持可用。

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

`fold` 拥有接收、聚合、投递和控制协议。`sql` 分别定义两侧持久化契约。`web` 是浏览器值班台。`exercise` 是生产演练入口，其中 `exercise.acceptance` 是切流水位验收套件（见上节），`exercise.probes` 与 `exercise.run` 继续覆盖业务边界和并发演练。完整规则见 `PROJECT_SPEC.md`。
