"""验收专用写入剧本：八路持续写入，每个样本走完整的迁桶/负值/撤回生命周期。

时间锚点与 exercise.client.START 相同（2026-01-01T00:00:00Z，整分钟），
因此 START+59 是该分钟第 59 秒，START+60 落入下一分钟的第 0 秒，
正好覆盖“秒 59 到 60 的迁桶”。
"""

ANCHOR_START = 1_767_225_600
WINDOW_END = ANCHOR_START + 300  # 覆盖第 0、1 分钟及 119 秒所在分钟
MIGRATION_SECOND_FROM = ANCHOR_START + 59
MIGRATION_SECOND_TO = ANCHOR_START + 60
NEG_CORRECTION_SECOND = ANCHOR_START + 119

AREA_SUFFIX = '-mig'

# 三个切换窗口在现场编排中的相对位置由 runner 决定；这里只给预算与节奏。
DEFAULT_WRITERS = 8
DEFAULT_BUDGET_SECONDS = 45.0
OLD_READ_DELAY_MS = 420  # 大于一次切换+重载的典型耗时，保证旧读在途跨操作


def area_for(prefix):
    return f'{prefix}{AREA_SUFFIX}'


def cycle_events(prefix, worker, cycle):
    """返回一个样本的四次有序写入：(role, body, is_first_write)。

    m59  首写（201）：第 0 分钟第 59 秒，负单位（-1..-5），落在旧分钟桶；
    m60  修订（201）：第 1 分钟第 0 秒，正单位 7，样本整体迁到新分钟桶；
    mneg 修订（201）：第 1 分钟第 59 秒，负单位 -5，形成负值更正；
    mwd  撤回（201）：同秒空 units，撤去该样本全部贡献。
    """
    name = f'{prefix}-w{worker}-c{cycle}'
    area = area_for(prefix)
    negative = -((int(worker) + int(cycle)) % 5 + 1)
    return [
        ('m59', dict(sample=name, token=f'{name}.r0', expect=0, area=area,
                     second=MIGRATION_SECOND_FROM, units=negative), True),
        ('m60', dict(sample=name, token=f'{name}.r1', expect=1, area=area,
                     second=MIGRATION_SECOND_TO, units=7), False),
        ('mneg', dict(sample=name, token=f'{name}.r2', expect=2, area=area,
                      second=NEG_CORRECTION_SECOND, units=-5), False),
        ('mwd', dict(sample=name, token=f'{name}.r3', expect=3, area=area,
                     second=NEG_CORRECTION_SECOND, units=None), False),
    ]


def window_params(prefix):
    return dict(start=ANCHOR_START, end=WINDOW_END, area=area_for(prefix))
