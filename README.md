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
| `GET /v1/reconcile` | 指定 `area`、整分钟 `minute` 和两条交班水位 `from`、`to`（区间 `(from,to]`），可选 `lane`。返回两端桶快照、按回执顺序的逐修订归因台账（`enter` 进桶 / `leave` 出桶 / `change` 留桶改值 / `unchanged` 同值 / `outside` 无关）、每条记录的 `seq`/`rev`/`sample`/`token`/`digest`、增量重算校验 `recompute.ok` 与稳定的 `ledger_digest`。 |
| `GET /v1/panel` | 当前路由、设置、两侧水位、最近核验和操作记录。 |
| `POST /v1/proofs` | 可传 `at`，省略时核对原始账当前水位。返回 `passed`、状态和凭据号。 |
| `POST /v1/route` | 提供期望 `epoch`、凭据 `certificate` 及目标 `lane`。 |
| `POST /v1/reload` | 提供当前 `edition`，以及需要更新的 `hold`、`max_lag`（0–32）或 `query_delay_ms`（0–500）。 |

修订示例使用 `{"sample":"probe-7","token":"probe-7.0","expect":0,"area":"estuary","second":1767225659,"units":11}`。把同一采样改到下一分钟可提交 `{"sample":"probe-7","token":"probe-7.1","expect":1,"area":"estuary","second":1767225660,"units":-4}`。

## 两水位换样对照（复核漏检专项）

两次交班水位的桶报表只有条数和总数，“一分钟撤一条 9、补另一条 9”这种净额换样在报表上完全不可见。`GET /v1/reconcile` 以原始账回执链为身份源，按 `(from,to]` 回执顺序重放每条修订的 `previous -> body`，对指定 `(area, minute)` 桶逐笔归因：

- `enter`：旧版本不在本桶、新版本在本桶（首次登记、从其它分钟/区迁入、迁出后迁回）；
- `leave`：旧版本在本桶、新版本不在（跨桶迁走或空单位撤回）；
- `change`：新旧版本同属本桶但单位数变化（留在桶内改值）；
- `unchanged`：同桶同值的新版本（零增量，仍保留回执身份）；
- `outside`：区间内与本桶无关的记录（无关桶/无关区噪声），单列在 `outside` 而不进台账。

样本迁出又迁回时，`leave` 与 `enter` 两行都会出现，即使最终值恢复。响应的 `recompute` 用 W1 快照加台账增量重算 W2 的 `n`/`total`，`ledger_digest` 是身份与归因的稳定指纹，两次查询或两条读路应得到同一指纹。

可重复的真实验收（造 128 条区间内修订，含 9 换 9、迁出迁回、改值复原、净额抵消，以及区间外/无关桶噪声；八路写入期间完成双读路切换、每路 200 次 P95 基准和两次子进程一致性比对）：

```sh
MF_API=http://127.0.0.1:8080 python -m exercise.reconcile_audit run --tag r003 --writers 8 --calls 200 \
  --report reports/r003-reconcile-report.json
```

最近一次固定坐标的验收证据见 `reports/r003-reconcile-report.md`（同内容 JSON 为 `reports/r003-reconcile-report.json`）：区 `r003-watch`、分钟 `1767312000`（2026-01-02T00:00:00Z）、水位 `1663 -> 1791`；两端桶均为 `n=31,total=1891`（换样漏检现场），台账 72 笔影响本桶（进 14/出 14/改值 42/同值 2）+ 56 笔无关；换样两笔为回执 `seq=1664`（`r003-nine-out` 出桶 −1/−9）与 `seq=1665`（`r003-nine-in` 进桶 +1/+9）；八路 1119 次写入期间 journal/rollup 对照 P95 分别 13.7 ms / 6.0 ms（限值 300 ms），双读路与两次独立进程指纹均为 `cadde49c…d7ef7`，11 项检查全部 PASS。

只查询、便于两次结果 `diff`：

```sh
python -m exercise.reconcile_audit query --area r003-watch --minute 1767312000 \
  --from 1663 --to 1791 --lane journal --canonical
```

201 是首次持久回执，200 可表示重投同一回执。409 按 `code` 区分业务冲突与控制冲突。425 表示所选目标的水位暂未可读，响应附可读及所需水位。读取同一回执线可用于复算。服务本身可重新启动，暂缓应用属于持久控制状态。

## 结构

`fold` 拥有接收、聚合、投递和控制协议。`sql` 分别定义两侧持久化契约。`web` 是浏览器值班台。`exercise` 是生产演练入口。自动化测试套件延后，当前验证使用独立容器运行正常和业务边界流程。完整规则见 `PROJECT_SPEC.md`。
