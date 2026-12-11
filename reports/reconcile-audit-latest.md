# 折汞 R003 水位对照复核报告

- 生成时间（UTC）：2026-12-11T06:24:47.954+00:00
- 验收标签：`r003-a46b31c249`
- 指定区：`r003-a46b31c249-watch`；指定分钟桶：`1767312000`（2026-01-02T00:00:00+00:00）
- 两个交班水位：`from=2958`（W1）→ `to=3086`（W2），区间 `(W1, W2]` 左开右闭
- 区间内新修订：**128** 条（要求 ≥120）；窗口外基线 46 条、W2 之后补记与八路负载另计

## 1. 两端报表对照（漏检的换样）

| 水位 | 桶条数 n | 有符号总数 total | 对照读路 |
| --- | ---: | ---: | --- |
| W1 `2958` | 31 | 1891 | `journal`（rollup 同水位同值，见验收 `both_lanes_identical`） |
| W2 `3086` | 31 | 1891 | `journal`（rollup 同水位同值，见验收 `both_lanes_identical`） |

两端条数与总数**完全相同**（n=31，total=1891），普通两水位报表对照会判定“无变化”；回执顺序台账显示期间共有 **72** 条修订真正作用于本桶（进桶 14、出桶 14、留桶改值 42、留桶同值 2），另有 56 条区间内无关桶/区记录被排除。

### 头条：撤一条 9、补进另一条 9

| 回执 seq | 样本 | 归因 | 原因 | Δn | Δtotal | 身份 digest |
| ---: | --- | --- | --- | ---: | ---: | --- |
| 2959 | `r003-a46b31c249-nine-out` | `leave` | withdraw | -1 | -9 | `99cc1978bc7e` |
| 2960 | `r003-a46b31c249-nine-in` | `enter` | register | +1 | +9 | `d16bc315d109` |

两条记录净额 (Δn=0, Δtotal=0)，但身份不同、动作相反，均可对到回执。

### 迁出又迁回（两次动作都可见，值已恢复）

| 样本 | 动作序列（按回执顺序） |
| --- | --- |
| `r003-a46b31c249-back-home` | seq2961:leave(move_out,Δtot-9) → seq2962:enter(move_in,Δtot+9) |
| `r003-a46b31c249-churn-0` | seq2999:leave(move_out,Δtot-20) → seq3000:enter(move_in,Δtot+20) |
| `r003-a46b31c249-churn-1` | seq3001:leave(move_out,Δtot-21) → seq3002:enter(move_in,Δtot+21) |

## 2. 主桶完整变动台账（按回执顺序）

| seq | rev | 样本 | 动作 | 原因 | 旧位置(区/分钟/单位) | 新位置(区/分钟/单位) | Δn | Δtotal | digest |
| ---: | ---: | --- | --- | --- | --- | --- | ---: | ---: | --- |
| 2959 | 2 | `r003-a46b31c249-nine-out` | `leave` | withdraw | r003-a46b31c249-watch/1767312000/9 | r003-a46b31c249-watch/1767312000/None | -1 | -9 | `99cc1978bc7e` |
| 2960 | 1 | `r003-a46b31c249-nine-in` | `enter` | register | — | r003-a46b31c249-watch/1767312000/9 | +1 | +9 | `d16bc315d109` |
| 2961 | 2 | `r003-a46b31c249-back-home` | `leave` | move_out | r003-a46b31c249-watch/1767312000/9 | r003-a46b31c249-watch/1767312060/9 | -1 | -9 | `2bae278044a1` |
| 2962 | 3 | `r003-a46b31c249-back-home` | `enter` | move_in | r003-a46b31c249-watch/1767312060/9 | r003-a46b31c249-watch/1767312000/9 | +1 | +9 | `c1b2cfe33dfa` |
| 2963 | 2 | `r003-a46b31c249-stay-0` | `change` | value | r003-a46b31c249-watch/1767312000/10 | r003-a46b31c249-watch/1767312000/13 | +0 | +3 | `d9f0db3d94c5` |
| 2964 | 3 | `r003-a46b31c249-stay-0` | `change` | value | r003-a46b31c249-watch/1767312000/13 | r003-a46b31c249-watch/1767312000/10 | +0 | -3 | `d75bb18ba14b` |
| 2965 | 2 | `r003-a46b31c249-stay-1` | `change` | value | r003-a46b31c249-watch/1767312000/11 | r003-a46b31c249-watch/1767312000/15 | +0 | +4 | `d91b8ec5ec95` |
| 2966 | 3 | `r003-a46b31c249-stay-1` | `change` | value | r003-a46b31c249-watch/1767312000/15 | r003-a46b31c249-watch/1767312000/11 | +0 | -4 | `088f63ff99ef` |
| 2967 | 2 | `r003-a46b31c249-stay-2` | `change` | value | r003-a46b31c249-watch/1767312000/12 | r003-a46b31c249-watch/1767312000/17 | +0 | +5 | `16a1e1441f52` |
| 2968 | 3 | `r003-a46b31c249-stay-2` | `change` | value | r003-a46b31c249-watch/1767312000/17 | r003-a46b31c249-watch/1767312000/12 | +0 | -5 | `7a172c45fb8b` |
| 2969 | 2 | `r003-a46b31c249-stay-3` | `change` | value | r003-a46b31c249-watch/1767312000/13 | r003-a46b31c249-watch/1767312000/19 | +0 | +6 | `826a77cd493a` |
| 2970 | 3 | `r003-a46b31c249-stay-3` | `change` | value | r003-a46b31c249-watch/1767312000/19 | r003-a46b31c249-watch/1767312000/13 | +0 | -6 | `4361f236e9e1` |
| 2971 | 2 | `r003-a46b31c249-stay-4` | `change` | value | r003-a46b31c249-watch/1767312000/14 | r003-a46b31c249-watch/1767312000/21 | +0 | +7 | `c39ab019fa7c` |
| 2972 | 3 | `r003-a46b31c249-stay-4` | `change` | value | r003-a46b31c249-watch/1767312000/21 | r003-a46b31c249-watch/1767312000/14 | +0 | -7 | `0f8e848409be` |
| 2973 | 2 | `r003-a46b31c249-stay-5` | `change` | value | r003-a46b31c249-watch/1767312000/15 | r003-a46b31c249-watch/1767312000/23 | +0 | +8 | `bfc3dabd5749` |
| 2974 | 3 | `r003-a46b31c249-stay-5` | `change` | value | r003-a46b31c249-watch/1767312000/23 | r003-a46b31c249-watch/1767312000/15 | +0 | -8 | `49d36873b33f` |
| 2975 | 2 | `r003-a46b31c249-stay2-0` | `change` | value | r003-a46b31c249-watch/1767312000/30 | r003-a46b31c249-watch/1767312000/32 | +0 | +2 | `e9dd21c2e980` |
| 2976 | 3 | `r003-a46b31c249-stay2-0` | `change` | value | r003-a46b31c249-watch/1767312000/32 | r003-a46b31c249-watch/1767312000/37 | +0 | +5 | `12a9fc350210` |
| 2977 | 4 | `r003-a46b31c249-stay2-0` | `change` | value | r003-a46b31c249-watch/1767312000/37 | r003-a46b31c249-watch/1767312000/30 | +0 | -7 | `b8ace832e538` |
| 2978 | 2 | `r003-a46b31c249-stay2-1` | `change` | value | r003-a46b31c249-watch/1767312000/31 | r003-a46b31c249-watch/1767312000/33 | +0 | +2 | `f76c0f296db3` |
| 2979 | 3 | `r003-a46b31c249-stay2-1` | `change` | value | r003-a46b31c249-watch/1767312000/33 | r003-a46b31c249-watch/1767312000/38 | +0 | +5 | `4230265e1867` |
| 2980 | 4 | `r003-a46b31c249-stay2-1` | `change` | value | r003-a46b31c249-watch/1767312000/38 | r003-a46b31c249-watch/1767312000/31 | +0 | -7 | `072aa175ba1c` |
| 2981 | 2 | `r003-a46b31c249-stay2-2` | `change` | value | r003-a46b31c249-watch/1767312000/32 | r003-a46b31c249-watch/1767312000/34 | +0 | +2 | `17a9d1b3724e` |
| 2982 | 3 | `r003-a46b31c249-stay2-2` | `change` | value | r003-a46b31c249-watch/1767312000/34 | r003-a46b31c249-watch/1767312000/39 | +0 | +5 | `bd4e98851395` |
| 2983 | 4 | `r003-a46b31c249-stay2-2` | `change` | value | r003-a46b31c249-watch/1767312000/39 | r003-a46b31c249-watch/1767312000/32 | +0 | -7 | `527f24e141c2` |
| 2984 | 2 | `r003-a46b31c249-stay2-3` | `change` | value | r003-a46b31c249-watch/1767312000/33 | r003-a46b31c249-watch/1767312000/35 | +0 | +2 | `d6f4550dc5f3` |
| 2985 | 3 | `r003-a46b31c249-stay2-3` | `change` | value | r003-a46b31c249-watch/1767312000/35 | r003-a46b31c249-watch/1767312000/40 | +0 | +5 | `6ffb2ea87747` |
| 2986 | 4 | `r003-a46b31c249-stay2-3` | `change` | value | r003-a46b31c249-watch/1767312000/40 | r003-a46b31c249-watch/1767312000/33 | +0 | -7 | `319788358cb8` |
| 2987 | 2 | `r003-a46b31c249-stay2-4` | `change` | value | r003-a46b31c249-watch/1767312000/34 | r003-a46b31c249-watch/1767312000/36 | +0 | +2 | `ad509e079ce4` |
| 2988 | 3 | `r003-a46b31c249-stay2-4` | `change` | value | r003-a46b31c249-watch/1767312000/36 | r003-a46b31c249-watch/1767312000/41 | +0 | +5 | `2159a5cdfebf` |
| 2989 | 4 | `r003-a46b31c249-stay2-4` | `change` | value | r003-a46b31c249-watch/1767312000/41 | r003-a46b31c249-watch/1767312000/34 | +0 | -7 | `595913004a69` |
| 2990 | 2 | `r003-a46b31c249-stay2-5` | `change` | value | r003-a46b31c249-watch/1767312000/35 | r003-a46b31c249-watch/1767312000/37 | +0 | +2 | `6401fdcac6a6` |
| 2991 | 3 | `r003-a46b31c249-stay2-5` | `change` | value | r003-a46b31c249-watch/1767312000/37 | r003-a46b31c249-watch/1767312000/42 | +0 | +5 | `0a95c8397fcb` |
| 2992 | 4 | `r003-a46b31c249-stay2-5` | `change` | value | r003-a46b31c249-watch/1767312000/42 | r003-a46b31c249-watch/1767312000/35 | +0 | -7 | `a819d10ab6cd` |
| 2993 | 2 | `r003-a46b31c249-stay2-6` | `change` | value | r003-a46b31c249-watch/1767312000/36 | r003-a46b31c249-watch/1767312000/38 | +0 | +2 | `c145b19f3504` |
| 2994 | 3 | `r003-a46b31c249-stay2-6` | `change` | value | r003-a46b31c249-watch/1767312000/38 | r003-a46b31c249-watch/1767312000/43 | +0 | +5 | `8b1e039199e6` |
| 2995 | 4 | `r003-a46b31c249-stay2-6` | `change` | value | r003-a46b31c249-watch/1767312000/43 | r003-a46b31c249-watch/1767312000/36 | +0 | -7 | `6f0ba060aff8` |
| 2996 | 2 | `r003-a46b31c249-stay2-7` | `change` | value | r003-a46b31c249-watch/1767312000/37 | r003-a46b31c249-watch/1767312000/39 | +0 | +2 | `7013a6406e35` |
| 2997 | 3 | `r003-a46b31c249-stay2-7` | `change` | value | r003-a46b31c249-watch/1767312000/39 | r003-a46b31c249-watch/1767312000/44 | +0 | +5 | `9464775b6a64` |
| 2998 | 4 | `r003-a46b31c249-stay2-7` | `change` | value | r003-a46b31c249-watch/1767312000/44 | r003-a46b31c249-watch/1767312000/37 | +0 | -7 | `40da2db0743d` |
| 2999 | 2 | `r003-a46b31c249-churn-0` | `leave` | move_out | r003-a46b31c249-watch/1767312000/20 | r003-a46b31c249-watch/1767312060/20 | -1 | -20 | `d427ff71ae81` |
| 3000 | 3 | `r003-a46b31c249-churn-0` | `enter` | move_in | r003-a46b31c249-watch/1767312060/20 | r003-a46b31c249-watch/1767312000/20 | +1 | +20 | `43a423447fd1` |
| 3001 | 2 | `r003-a46b31c249-churn-1` | `leave` | move_out | r003-a46b31c249-watch/1767312000/21 | r003-a46b31c249-watch/1767312060/21 | -1 | -21 | `b6915aeb7b35` |
| 3002 | 3 | `r003-a46b31c249-churn-1` | `enter` | move_in | r003-a46b31c249-watch/1767312060/21 | r003-a46b31c249-watch/1767312000/21 | +1 | +21 | `8dfff21b57ce` |
| 3003 | 2 | `r003-a46b31c249-churn-2` | `leave` | move_out | r003-a46b31c249-watch/1767312000/22 | r003-a46b31c249-watch/1767312060/22 | -1 | -22 | `7c15c759c889` |
| 3004 | 3 | `r003-a46b31c249-churn-2` | `enter` | move_in | r003-a46b31c249-watch/1767312060/22 | r003-a46b31c249-watch/1767312000/22 | +1 | +22 | `4663f78d239c` |
| 3005 | 2 | `r003-a46b31c249-churn-3` | `leave` | move_out | r003-a46b31c249-watch/1767312000/23 | r003-a46b31c249-watch/1767312060/23 | -1 | -23 | `1cc2481db013` |
| 3006 | 3 | `r003-a46b31c249-churn-3` | `enter` | move_in | r003-a46b31c249-watch/1767312060/23 | r003-a46b31c249-watch/1767312000/23 | +1 | +23 | `93f49246827f` |
| 3007 | 2 | `r003-a46b31c249-churn-4` | `leave` | move_out | r003-a46b31c249-watch/1767312000/24 | r003-a46b31c249-watch/1767312060/24 | -1 | -24 | `f2fb2dbe53a6` |
| 3008 | 3 | `r003-a46b31c249-churn-4` | `enter` | move_in | r003-a46b31c249-watch/1767312060/24 | r003-a46b31c249-watch/1767312000/24 | +1 | +24 | `69171cd977ac` |
| 3009 | 2 | `r003-a46b31c249-churn-5` | `leave` | move_out | r003-a46b31c249-watch/1767312000/25 | r003-a46b31c249-watch/1767312060/25 | -1 | -25 | `21864c70ac8d` |
| 3010 | 3 | `r003-a46b31c249-churn-5` | `enter` | move_in | r003-a46b31c249-watch/1767312060/25 | r003-a46b31c249-watch/1767312000/25 | +1 | +25 | `bb73afee90a9` |
| 3011 | 2 | `r003-a46b31c249-churn-6` | `leave` | move_out | r003-a46b31c249-watch/1767312000/26 | r003-a46b31c249-watch/1767312060/26 | -1 | -26 | `a6949de72c60` |
| 3012 | 3 | `r003-a46b31c249-churn-6` | `enter` | move_in | r003-a46b31c249-watch/1767312060/26 | r003-a46b31c249-watch/1767312000/26 | +1 | +26 | `6c40cae32c6e` |
| 3013 | 2 | `r003-a46b31c249-churn-7` | `leave` | move_out | r003-a46b31c249-watch/1767312000/27 | r003-a46b31c249-watch/1767312060/27 | -1 | -27 | `5f8f0ac76a89` |
| 3014 | 3 | `r003-a46b31c249-churn-7` | `enter` | move_in | r003-a46b31c249-watch/1767312060/27 | r003-a46b31c249-watch/1767312000/27 | +1 | +27 | `812e951c1284` |
| 3015 | 1 | `r003-a46b31c249-cancel-0` | `enter` | register | — | r003-a46b31c249-watch/1767312000/7 | +1 | +7 | `40b28bfd8ab7` |
| 3016 | 2 | `r003-a46b31c249-cancel-0` | `leave` | withdraw | r003-a46b31c249-watch/1767312000/7 | r003-a46b31c249-watch/1767312000/None | -1 | -7 | `106ac1518360` |
| 3017 | 1 | `r003-a46b31c249-cancel-1` | `enter` | register | — | r003-a46b31c249-watch/1767312000/7 | +1 | +7 | `eddaa41a5e2b` |
| 3018 | 2 | `r003-a46b31c249-cancel-1` | `leave` | withdraw | r003-a46b31c249-watch/1767312000/7 | r003-a46b31c249-watch/1767312000/None | -1 | -7 | `f363c5889f77` |
| 3019 | 1 | `r003-a46b31c249-cancel-2` | `enter` | register | — | r003-a46b31c249-watch/1767312000/7 | +1 | +7 | `442aee141e0e` |
| 3020 | 2 | `r003-a46b31c249-cancel-2` | `leave` | withdraw | r003-a46b31c249-watch/1767312000/7 | r003-a46b31c249-watch/1767312000/None | -1 | -7 | `4bcad2e16a69` |
| 3021 | 1 | `r003-a46b31c249-cancel-3` | `enter` | register | — | r003-a46b31c249-watch/1767312000/7 | +1 | +7 | `bdf369c20432` |
| 3022 | 2 | `r003-a46b31c249-cancel-3` | `leave` | withdraw | r003-a46b31c249-watch/1767312000/7 | r003-a46b31c249-watch/1767312000/None | -1 | -7 | `70c599c41753` |
| 3023 | 2 | `r003-a46b31c249-shift-0` | `change` | value | r003-a46b31c249-watch/1767312000/100 | r003-a46b31c249-watch/1767312000/105 | +0 | +5 | `762ec6331362` |
| 3024 | 3 | `r003-a46b31c249-shift-0` | `change` | value | r003-a46b31c249-watch/1767312000/105 | r003-a46b31c249-watch/1767312000/100 | +0 | -5 | `c6c746a08507` |
| 3025 | 2 | `r003-a46b31c249-shift-1` | `change` | value | r003-a46b31c249-watch/1767312000/100 | r003-a46b31c249-watch/1767312000/106 | +0 | +6 | `248036e6f0b0` |
| 3026 | 3 | `r003-a46b31c249-shift-1` | `change` | value | r003-a46b31c249-watch/1767312000/106 | r003-a46b31c249-watch/1767312000/100 | +0 | -6 | `02a233c54a6c` |
| 3027 | 2 | `r003-a46b31c249-shift-2` | `change` | value | r003-a46b31c249-watch/1767312000/100 | r003-a46b31c249-watch/1767312000/107 | +0 | +7 | `152e506de053` |
| 3028 | 3 | `r003-a46b31c249-shift-2` | `change` | value | r003-a46b31c249-watch/1767312000/107 | r003-a46b31c249-watch/1767312000/100 | +0 | -7 | `b97390841812` |
| 3085 | 2 | `r003-a46b31c249-same-keep` | `unchanged` | same | r003-a46b31c249-watch/1767312000/42 | r003-a46b31c249-watch/1767312000/42 | +0 | +0 | `b6c42d6f2b7e` |
| 3086 | 2 | `r003-a46b31c249-net-pos` | `unchanged` | same | r003-a46b31c249-watch/1767312000/4 | r003-a46b31c249-watch/1767312000/4 | +0 | +0 | `4d8b469dd247` |

## 3. 重算与独立验收

- 顺序重算：W1 (31, 1891) + 台账增量 (+0, +0) = (31, 1891)；W2 报表实测 (31, 1891)；**recompute.ok=true**。
- `at_least_120_in_window`: **PASS** — 计划内窗口修订 128 条；公开回执分页在 (2958,3086] 取到 128 条
- `oracle_attribution_match`: **PASS** — 客户端独立分类器（仅用 /v1/revisions 回执）与 /v1/reconcile 入账逐条一致
- `client_replay_recomputes_endpoint`: **PASS** — 顺序累加得 (31,1891)，W2 实测 (31,1891)
- `swap9_visible`: **PASS** — nine-out 出桶 -1/-9 与 nine-in 进桶 +1/+9 均在台账且对得到 seq/digest
- `out_and_back_both_actions`: **PASS** — back-home 与 8 个 churn 样本的迁出/迁回两条动作均按回执顺序出现，迁回值恢复
- `aggregate_blind_spot_reproduced`: **PASS** — 主桶 W1/W2 报表均为 n=31,total=1891
- `both_lanes_identical`: **PASS** — 八路写入期间与追平后，journal/rollup 两读路在 W1/W2 的桶快照、台账规范核心均一致
- `p95_under_300ms_under_8_writers`: **PASS** — journal P95=20.33ms；rollup P95=6.093ms；八路确认 897 写
- `two_process_results_identical`: **PASS** — 两次独立 `query --canonical` 进程输出与 HTTP 规范核心完全相同
- `benchmark_identity_stable`: **PASS** — 两读路各 100 次查询的 ledger_digest 与逐条归因无漂移
- `secondary_bucket_nonzero_recompute`: **PASS** — B1=(r003-a46b31c249-watch,1767312060) W1 {'area': 'r003-a46b31c249-watch', 'minute': 1767312060, 'n': 4, 'total': 10} -> W2 {'area': 'r003-a46b31c249-watch', 'minute': 1767312060, 'n': 20, 'total': 3}，recompute.ok=True

## 4. 八路写入下的读路切换与 P95

- 并发写入：8 路，确认 897 条初次回执、重放 72 次（均返回同一回执）。
- 读路切换（写入期间，凭据+代次+覆盖线校验通过）：代次 10 切到 `rollup`（switch-to-rollup）；代次 11 切到 `journal`（switch-to-journal）

| 查询读路 | 调用数 | P50 ms | P95 ms | P99 ms | max ms | 300 ms 限值 |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| `journal` | 100 | 14.208 | **20.33** | 22.558 | 22.691 | PASS |
| `rollup` | 100 | 4.194 | **6.093** | 6.426 | 9.622 | PASS |

- 两次独立进程 `query --canonical` 结果完全一致：**是**；双读路 ledger_digest 一致：**是**（写入期间规范核心一致：是）；基准全部 200 次响应身份/归因无漂移：**是**；客户端独立预言机一致：**是**。
- 台账指纹（journal/rollup/两次子进程相同）：`680d04a31d81fe72c732c1eba92857e69ca7066a248dd0682d33c1c49630a5b5`

## 5. 复现命令

```sh
# 完整验收（随机标签，可重复；默认产出 reports/reconcile-audit-latest.json）
MF_API=http://127.0.0.1:8080 python -m exercise.reconcile_audit run --writers 8 --calls 200

# 固定本次坐标的两次对照查询，输出规范核心可直接 diff
python -m exercise.reconcile_audit query --area r003-a46b31c249-watch --minute 1767312000 --from 2958 --to 3086 --lane journal --canonical > /tmp/q1.json
python -m exercise.reconcile_audit query --area r003-a46b31c249-watch --minute 1767312000 --from 2958 --to 3086 --lane journal --canonical > /tmp/q2.json
diff /tmp/q1.json /tmp/q2.json
```
