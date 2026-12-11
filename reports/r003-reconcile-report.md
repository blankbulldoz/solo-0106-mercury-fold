# 折汞 R003 水位对照复核报告

- 生成时间（UTC）：2026-12-11T06:20:41.437+00:00
- 验收标签：`r003`
- 指定区：`r003-watch`；指定分钟桶：`1767312000`（2026-01-02T00:00:00+00:00）
- 两个交班水位：`from=1663`（W1）→ `to=1791`（W2），区间 `(W1, W2]` 左开右闭
- 区间内新修订：**128** 条（要求 ≥120）；窗口外基线 46 条、W2 之后补记与八路负载另计

## 1. 两端报表对照（漏检的换样）

| 水位 | 桶条数 n | 有符号总数 total | 对照读路 |
| --- | ---: | ---: | --- |
| W1 `1663` | 31 | 1891 | `journal`（rollup 同水位同值，见验收 `both_lanes_identical`） |
| W2 `1791` | 31 | 1891 | `journal`（rollup 同水位同值，见验收 `both_lanes_identical`） |

两端条数与总数**完全相同**（n=31，total=1891），普通两水位报表对照会判定“无变化”；回执顺序台账显示期间共有 **72** 条修订真正作用于本桶（进桶 14、出桶 14、留桶改值 42、留桶同值 2），另有 56 条区间内无关桶/区记录被排除。

### 头条：撤一条 9、补进另一条 9

| 回执 seq | 样本 | 归因 | 原因 | Δn | Δtotal | 身份 digest |
| ---: | --- | --- | --- | ---: | ---: | --- |
| 1664 | `r003-nine-out` | `leave` | withdraw | -1 | -9 | `a99f7ed740e1` |
| 1665 | `r003-nine-in` | `enter` | register | +1 | +9 | `f8ef2704b913` |

两条记录净额 (Δn=0, Δtotal=0)，但身份不同、动作相反，均可对到回执。

### 迁出又迁回（两次动作都可见，值已恢复）

| 样本 | 动作序列（按回执顺序） |
| --- | --- |
| `r003-back-home` | seq1666:leave(move_out,Δtot-9) → seq1667:enter(move_in,Δtot+9) |
| `r003-churn-0` | seq1704:leave(move_out,Δtot-20) → seq1705:enter(move_in,Δtot+20) |
| `r003-churn-1` | seq1706:leave(move_out,Δtot-21) → seq1707:enter(move_in,Δtot+21) |

## 2. 主桶完整变动台账（按回执顺序）

| seq | rev | 样本 | 动作 | 原因 | 旧位置(区/分钟/单位) | 新位置(区/分钟/单位) | Δn | Δtotal | digest |
| ---: | ---: | --- | --- | --- | --- | --- | ---: | ---: | --- |
| 1664 | 2 | `r003-nine-out` | `leave` | withdraw | r003-watch/1767312000/9 | r003-watch/1767312000/None | -1 | -9 | `a99f7ed740e1` |
| 1665 | 1 | `r003-nine-in` | `enter` | register | — | r003-watch/1767312000/9 | +1 | +9 | `f8ef2704b913` |
| 1666 | 2 | `r003-back-home` | `leave` | move_out | r003-watch/1767312000/9 | r003-watch/1767312060/9 | -1 | -9 | `38af59fefc12` |
| 1667 | 3 | `r003-back-home` | `enter` | move_in | r003-watch/1767312060/9 | r003-watch/1767312000/9 | +1 | +9 | `31bc66a21923` |
| 1668 | 2 | `r003-stay-0` | `change` | value | r003-watch/1767312000/10 | r003-watch/1767312000/13 | +0 | +3 | `87044148d1f7` |
| 1669 | 3 | `r003-stay-0` | `change` | value | r003-watch/1767312000/13 | r003-watch/1767312000/10 | +0 | -3 | `f4c3951faf5b` |
| 1670 | 2 | `r003-stay-1` | `change` | value | r003-watch/1767312000/11 | r003-watch/1767312000/15 | +0 | +4 | `1489b5f912dc` |
| 1671 | 3 | `r003-stay-1` | `change` | value | r003-watch/1767312000/15 | r003-watch/1767312000/11 | +0 | -4 | `ad2956ecb531` |
| 1672 | 2 | `r003-stay-2` | `change` | value | r003-watch/1767312000/12 | r003-watch/1767312000/17 | +0 | +5 | `36472a4f41fb` |
| 1673 | 3 | `r003-stay-2` | `change` | value | r003-watch/1767312000/17 | r003-watch/1767312000/12 | +0 | -5 | `beac4af0fcbe` |
| 1674 | 2 | `r003-stay-3` | `change` | value | r003-watch/1767312000/13 | r003-watch/1767312000/19 | +0 | +6 | `d3ad1462c0f5` |
| 1675 | 3 | `r003-stay-3` | `change` | value | r003-watch/1767312000/19 | r003-watch/1767312000/13 | +0 | -6 | `569e3ce934a0` |
| 1676 | 2 | `r003-stay-4` | `change` | value | r003-watch/1767312000/14 | r003-watch/1767312000/21 | +0 | +7 | `57ba27da97cd` |
| 1677 | 3 | `r003-stay-4` | `change` | value | r003-watch/1767312000/21 | r003-watch/1767312000/14 | +0 | -7 | `dce53ab9e69e` |
| 1678 | 2 | `r003-stay-5` | `change` | value | r003-watch/1767312000/15 | r003-watch/1767312000/23 | +0 | +8 | `9d54257c0e5d` |
| 1679 | 3 | `r003-stay-5` | `change` | value | r003-watch/1767312000/23 | r003-watch/1767312000/15 | +0 | -8 | `e382e28d9d18` |
| 1680 | 2 | `r003-stay2-0` | `change` | value | r003-watch/1767312000/30 | r003-watch/1767312000/32 | +0 | +2 | `1a0c7b7d4bc1` |
| 1681 | 3 | `r003-stay2-0` | `change` | value | r003-watch/1767312000/32 | r003-watch/1767312000/37 | +0 | +5 | `1164b16eeff1` |
| 1682 | 4 | `r003-stay2-0` | `change` | value | r003-watch/1767312000/37 | r003-watch/1767312000/30 | +0 | -7 | `b51f9ae9ef23` |
| 1683 | 2 | `r003-stay2-1` | `change` | value | r003-watch/1767312000/31 | r003-watch/1767312000/33 | +0 | +2 | `09af1fca7fb1` |
| 1684 | 3 | `r003-stay2-1` | `change` | value | r003-watch/1767312000/33 | r003-watch/1767312000/38 | +0 | +5 | `b19ef4f15527` |
| 1685 | 4 | `r003-stay2-1` | `change` | value | r003-watch/1767312000/38 | r003-watch/1767312000/31 | +0 | -7 | `d7e0b86683c4` |
| 1686 | 2 | `r003-stay2-2` | `change` | value | r003-watch/1767312000/32 | r003-watch/1767312000/34 | +0 | +2 | `4fd0a1ec05cf` |
| 1687 | 3 | `r003-stay2-2` | `change` | value | r003-watch/1767312000/34 | r003-watch/1767312000/39 | +0 | +5 | `51184f169089` |
| 1688 | 4 | `r003-stay2-2` | `change` | value | r003-watch/1767312000/39 | r003-watch/1767312000/32 | +0 | -7 | `ad8429d0205b` |
| 1689 | 2 | `r003-stay2-3` | `change` | value | r003-watch/1767312000/33 | r003-watch/1767312000/35 | +0 | +2 | `4740251eebf6` |
| 1690 | 3 | `r003-stay2-3` | `change` | value | r003-watch/1767312000/35 | r003-watch/1767312000/40 | +0 | +5 | `a6b789c5684c` |
| 1691 | 4 | `r003-stay2-3` | `change` | value | r003-watch/1767312000/40 | r003-watch/1767312000/33 | +0 | -7 | `4afeaae6ce5e` |
| 1692 | 2 | `r003-stay2-4` | `change` | value | r003-watch/1767312000/34 | r003-watch/1767312000/36 | +0 | +2 | `62b4eac19682` |
| 1693 | 3 | `r003-stay2-4` | `change` | value | r003-watch/1767312000/36 | r003-watch/1767312000/41 | +0 | +5 | `ed36f13c9708` |
| 1694 | 4 | `r003-stay2-4` | `change` | value | r003-watch/1767312000/41 | r003-watch/1767312000/34 | +0 | -7 | `89452ba1d8c4` |
| 1695 | 2 | `r003-stay2-5` | `change` | value | r003-watch/1767312000/35 | r003-watch/1767312000/37 | +0 | +2 | `434f78e497cd` |
| 1696 | 3 | `r003-stay2-5` | `change` | value | r003-watch/1767312000/37 | r003-watch/1767312000/42 | +0 | +5 | `08db059a9634` |
| 1697 | 4 | `r003-stay2-5` | `change` | value | r003-watch/1767312000/42 | r003-watch/1767312000/35 | +0 | -7 | `5bcd1320a61c` |
| 1698 | 2 | `r003-stay2-6` | `change` | value | r003-watch/1767312000/36 | r003-watch/1767312000/38 | +0 | +2 | `a93ea44bfb34` |
| 1699 | 3 | `r003-stay2-6` | `change` | value | r003-watch/1767312000/38 | r003-watch/1767312000/43 | +0 | +5 | `f479b91cef52` |
| 1700 | 4 | `r003-stay2-6` | `change` | value | r003-watch/1767312000/43 | r003-watch/1767312000/36 | +0 | -7 | `2cf3357d498b` |
| 1701 | 2 | `r003-stay2-7` | `change` | value | r003-watch/1767312000/37 | r003-watch/1767312000/39 | +0 | +2 | `c857a178ad84` |
| 1702 | 3 | `r003-stay2-7` | `change` | value | r003-watch/1767312000/39 | r003-watch/1767312000/44 | +0 | +5 | `4fb68b78cd51` |
| 1703 | 4 | `r003-stay2-7` | `change` | value | r003-watch/1767312000/44 | r003-watch/1767312000/37 | +0 | -7 | `3376947c2498` |
| 1704 | 2 | `r003-churn-0` | `leave` | move_out | r003-watch/1767312000/20 | r003-watch/1767312060/20 | -1 | -20 | `b72d5e5de703` |
| 1705 | 3 | `r003-churn-0` | `enter` | move_in | r003-watch/1767312060/20 | r003-watch/1767312000/20 | +1 | +20 | `90fb0505ed19` |
| 1706 | 2 | `r003-churn-1` | `leave` | move_out | r003-watch/1767312000/21 | r003-watch/1767312060/21 | -1 | -21 | `6c13d115fafa` |
| 1707 | 3 | `r003-churn-1` | `enter` | move_in | r003-watch/1767312060/21 | r003-watch/1767312000/21 | +1 | +21 | `9a3fc6c13190` |
| 1708 | 2 | `r003-churn-2` | `leave` | move_out | r003-watch/1767312000/22 | r003-watch/1767312060/22 | -1 | -22 | `c3f4f4fbe62d` |
| 1709 | 3 | `r003-churn-2` | `enter` | move_in | r003-watch/1767312060/22 | r003-watch/1767312000/22 | +1 | +22 | `aaa05af39635` |
| 1710 | 2 | `r003-churn-3` | `leave` | move_out | r003-watch/1767312000/23 | r003-watch/1767312060/23 | -1 | -23 | `5c6c965fc051` |
| 1711 | 3 | `r003-churn-3` | `enter` | move_in | r003-watch/1767312060/23 | r003-watch/1767312000/23 | +1 | +23 | `cefe21c605ff` |
| 1712 | 2 | `r003-churn-4` | `leave` | move_out | r003-watch/1767312000/24 | r003-watch/1767312060/24 | -1 | -24 | `3581e8ff20ce` |
| 1713 | 3 | `r003-churn-4` | `enter` | move_in | r003-watch/1767312060/24 | r003-watch/1767312000/24 | +1 | +24 | `2460aa0c3501` |
| 1714 | 2 | `r003-churn-5` | `leave` | move_out | r003-watch/1767312000/25 | r003-watch/1767312060/25 | -1 | -25 | `5a3f6047879a` |
| 1715 | 3 | `r003-churn-5` | `enter` | move_in | r003-watch/1767312060/25 | r003-watch/1767312000/25 | +1 | +25 | `3e1bc7eb2146` |
| 1716 | 2 | `r003-churn-6` | `leave` | move_out | r003-watch/1767312000/26 | r003-watch/1767312060/26 | -1 | -26 | `1a7982f4e838` |
| 1717 | 3 | `r003-churn-6` | `enter` | move_in | r003-watch/1767312060/26 | r003-watch/1767312000/26 | +1 | +26 | `25bc3f9ad61d` |
| 1718 | 2 | `r003-churn-7` | `leave` | move_out | r003-watch/1767312000/27 | r003-watch/1767312060/27 | -1 | -27 | `2d374995a750` |
| 1719 | 3 | `r003-churn-7` | `enter` | move_in | r003-watch/1767312060/27 | r003-watch/1767312000/27 | +1 | +27 | `dac2bddc32aa` |
| 1720 | 1 | `r003-cancel-0` | `enter` | register | — | r003-watch/1767312000/7 | +1 | +7 | `5e5c6323ea54` |
| 1721 | 2 | `r003-cancel-0` | `leave` | withdraw | r003-watch/1767312000/7 | r003-watch/1767312000/None | -1 | -7 | `7843da903186` |
| 1722 | 1 | `r003-cancel-1` | `enter` | register | — | r003-watch/1767312000/7 | +1 | +7 | `07f05a67ae58` |
| 1723 | 2 | `r003-cancel-1` | `leave` | withdraw | r003-watch/1767312000/7 | r003-watch/1767312000/None | -1 | -7 | `2a34341176e6` |
| 1724 | 1 | `r003-cancel-2` | `enter` | register | — | r003-watch/1767312000/7 | +1 | +7 | `9adc2a693420` |
| 1725 | 2 | `r003-cancel-2` | `leave` | withdraw | r003-watch/1767312000/7 | r003-watch/1767312000/None | -1 | -7 | `a8714086c794` |
| 1726 | 1 | `r003-cancel-3` | `enter` | register | — | r003-watch/1767312000/7 | +1 | +7 | `94c9bf4f5934` |
| 1727 | 2 | `r003-cancel-3` | `leave` | withdraw | r003-watch/1767312000/7 | r003-watch/1767312000/None | -1 | -7 | `e4a4c8e4ea6b` |
| 1728 | 2 | `r003-shift-0` | `change` | value | r003-watch/1767312000/100 | r003-watch/1767312000/105 | +0 | +5 | `a84f1decc301` |
| 1729 | 3 | `r003-shift-0` | `change` | value | r003-watch/1767312000/105 | r003-watch/1767312000/100 | +0 | -5 | `505d0fa08ce2` |
| 1730 | 2 | `r003-shift-1` | `change` | value | r003-watch/1767312000/100 | r003-watch/1767312000/106 | +0 | +6 | `e7e7df225790` |
| 1731 | 3 | `r003-shift-1` | `change` | value | r003-watch/1767312000/106 | r003-watch/1767312000/100 | +0 | -6 | `3ba9b57faee7` |
| 1732 | 2 | `r003-shift-2` | `change` | value | r003-watch/1767312000/100 | r003-watch/1767312000/107 | +0 | +7 | `de78bfdbf7ba` |
| 1733 | 3 | `r003-shift-2` | `change` | value | r003-watch/1767312000/107 | r003-watch/1767312000/100 | +0 | -7 | `cac299709dc9` |
| 1790 | 2 | `r003-same-keep` | `unchanged` | same | r003-watch/1767312000/42 | r003-watch/1767312000/42 | +0 | +0 | `20f78ee8de6a` |
| 1791 | 2 | `r003-net-pos` | `unchanged` | same | r003-watch/1767312000/4 | r003-watch/1767312000/4 | +0 | +0 | `522b6575f8dc` |

## 3. 重算与独立验收

- 顺序重算：W1 (31, 1891) + 台账增量 (+0, +0) = (31, 1891)；W2 报表实测 (31, 1891)；**recompute.ok=true**。
- `at_least_120_in_window`: **PASS** — 计划内窗口修订 128 条；公开回执分页在 (1663,1791] 取到 128 条
- `oracle_attribution_match`: **PASS** — 客户端独立分类器（仅用 /v1/revisions 回执）与 /v1/reconcile 入账逐条一致
- `client_replay_recomputes_endpoint`: **PASS** — 顺序累加得 (31,1891)，W2 实测 (31,1891)
- `swap9_visible`: **PASS** — nine-out 出桶 -1/-9 与 nine-in 进桶 +1/+9 均在台账且对得到 seq/digest
- `out_and_back_both_actions`: **PASS** — back-home 与 8 个 churn 样本的迁出/迁回两条动作均按回执顺序出现，迁回值恢复
- `aggregate_blind_spot_reproduced`: **PASS** — 主桶 W1/W2 报表均为 n=31,total=1891
- `both_lanes_identical`: **PASS** — 八路写入期间与追平后，journal/rollup 两读路在 W1/W2 的桶快照、台账规范核心均一致
- `p95_under_300ms_under_8_writers`: **PASS** — journal P95=13.714ms；rollup P95=5.983ms；八路确认 1119 写
- `two_process_results_identical`: **PASS** — 两次独立 `query --canonical` 进程输出与 HTTP 规范核心完全相同
- `benchmark_identity_stable`: **PASS** — 两读路各 200 次查询的 ledger_digest 与逐条归因无漂移
- `secondary_bucket_nonzero_recompute`: **PASS** — B1=(r003-watch,1767312060) W1 {'area': 'r003-watch', 'minute': 1767312060, 'n': 4, 'total': 10} -> W2 {'area': 'r003-watch', 'minute': 1767312060, 'n': 20, 'total': 3}，recompute.ok=True

## 4. 八路写入下的读路切换与 P95

- 并发写入：8 路，确认 1119 条初次回执、重放 88 次（均返回同一回执）。
- 读路切换（写入期间，凭据+代次+覆盖线校验通过）：代次 8 切到 `rollup`（switch-to-rollup）；代次 9 切到 `journal`（switch-to-journal）

| 查询读路 | 调用数 | P50 ms | P95 ms | P99 ms | max ms | 300 ms 限值 |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| `journal` | 200 | 9.361 | **13.714** | 19.121 | 23.069 | PASS |
| `rollup` | 200 | 4.047 | **5.983** | 9.673 | 14.577 | PASS |

- 两次独立进程 `query --canonical` 结果完全一致：**是**；双读路 ledger_digest 一致：**是**（写入期间规范核心一致：是）；基准全部 400 次响应身份/归因无漂移：**是**；客户端独立预言机一致：**是**。
- 台账指纹（journal/rollup/两次子进程相同）：`cadde49c1ed0a5fae344419e739a31abca83624facad95cd4ec7b98b53ad7ef7`

## 5. 复现命令

```sh
# 完整验收（随机标签，可重复；默认产出 reports/reconcile-audit-latest.json）
MF_API=http://127.0.0.1:8080 python -m exercise.reconcile_audit run --writers 8 --calls 200

# 固定本次坐标的两次对照查询，输出规范核心可直接 diff
python -m exercise.reconcile_audit query --area r003-watch --minute 1767312000 --from 1663 --to 1791 --lane journal --canonical > /tmp/q1.json
python -m exercise.reconcile_audit query --area r003-watch --minute 1767312000 --from 1663 --to 1791 --lane journal --canonical > /tmp/q2.json
diff /tmp/q1.json /tmp/q2.json
```
