# 本地无容器演练台

生产部署（`compose.yaml`）使用两台 PostgreSQL、Redis 与独立的 api/publisher/calculator
进程。本目录用于没有 Docker/PostgreSQL/Redis 的开发环境：`harness.py` 用一个仅实现
fold 所用 SQL 子集的内存连接池，配合 `fakeredis` 的 Streams，让 `fold` 的真实接收、
发放、滚算、核验与换接模块原封不动地跑在单进程里。

它只服务于本地验证，不参与镜像构建（Dockerfile 只复制 `fold`、`web`、`exercise`）。

| 脚本 | 验证内容 |
| --- | --- |
| `merge_drill.py` | 八路背景写入下 12 次合并：同桶、跨桶/跨区、撤回式、链式与竞争拒绝；水位原子快照、副号冻结、原请求重发、正切/回切后的合并身份与历史桶、流重投不重复扣减；普通首写 P99 |
| `concurrency_check.py` | 同令牌并发只发一笔回执（其余幂等重放）；同对采样不同令牌只有一笔成功；合并与修订互斥 |
| `baseline_check.py` | 既有修订、撤回、跨分钟移动、双侧核验、流重投流程的回归 |

运行：

```sh
pip install psycopg[binary]==3.2.10 psycopg-pool==3.2.7 redis==5.2.1 fakeredis
python3 tooling/memharness/merge_drill.py
```
