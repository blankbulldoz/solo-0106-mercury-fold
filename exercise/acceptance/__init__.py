"""折汞切流水位验收检查（MercuryFold watermark acceptance）。

入口：
    python -m exercise.acceptance                 # 对线上入口跑八路并发验收
    python -m exercise.acceptance --selftest      # 用可控输入自检三种退出结果
    python -m exercise.acceptance --input a.json  # 离线复判一份验收输入/报告
    python -m exercise.acceptance --emit-fixtures dir

退出码：
    0 基线通过
    1 运行/输入/预算等错误
    2 途中固定水位的读证据与回执独立复算不符（第一条不符的读会被点名）
    3 缺少并发证据（空跑或串行回放、切换窗口无重叠首写）
"""

EXIT_PASS = 0
EXIT_ERROR = 1
EXIT_READ_MISMATCH = 2
EXIT_NO_CONCURRENCY = 3

WINDOW_FORWARD = 'forward'
WINDOW_RELOAD = 'reload'
WINDOW_ROLLBACK = 'rollback'
WINDOW_NAMES = (WINDOW_FORWARD, WINDOW_RELOAD, WINDOW_ROLLBACK)
WINDOW_LABELS = {
    WINDOW_FORWARD: '正切（读路正向切换）',
    WINDOW_RELOAD: '热重载（设定版本更新）',
    WINDOW_ROLLBACK: '回切（换回启动读源）',
}

SCHEMA = 'mercury-acceptance/v1'
