import {$, api} from './client.js';
import {refreshPanel} from './controls.js';

let planToken = null;

function setStats(scope, progress) {
  const box = $('reclaim-stats');
  box.hidden = false;
  $('rc-safe').textContent = `${scope.safe_entries} 条 / ${scope.safe_seqs} 回执`;
  $('rc-pending').textContent = `${scope.pending_entries} 条 / ${scope.pending_seqs} 回执`;
  $('rc-unconfirmed').textContent = `${scope.unconfirmed_entries} 条`;
  $('rc-boundary').textContent = String(scope.boundary_seq);
  $('reclaim-progress').textContent =
    `原始水位 ${progress.source_water} · 发放 ${progress.sent_water} · 滚算应用 ${progress.rollup_water}` +
    (progress.hold ? ' · 滚算暂缓中' : ' · 滚算运行中');
}

function renderPreview(data) {
  planToken = data.confirm_token || null;
  setStats(data.scope, data.progress);
  $('reclaim-scope').textContent =
    `当前流内 ${data.stream_entries} 条；安全可删 ${data.scope.safe_entries} 条，` +
    `已发未应用 ${data.scope.pending_entries} 条，身份待核 ${data.scope.unconfirmed_entries} 条。` +
    `确认范围冻结到安全水位 ${data.scope.boundary_seq}。`;
  $('reclaim-result').textContent = '';
  $('reclaim-run').disabled = !planToken || data.scope.safe_entries === 0;
}

function renderResult(result) {
  const c = result.counts || {};
  const lines = [
    `${result.idempotent ? '该确认已执行过，返回原回收结果（未重复删除）' : '回收完成'}：实际删除 ${result.deleted_entries} 条流消息`,
    `授权范围 ${c.authorized ?? result.scope?.authorized_entries ?? 0} 条；执行时已不存在 ${c.already_absent ?? result.already_absent ?? 0} 条；复核跳过 ${c.skipped_unsafe ?? result.skipped_unsafe ?? 0} 条`,
    result.actual_range?.first_deleted_id
      ? `实际回收区间：${result.actual_range.first_deleted_id} → ${result.actual_range.last_deleted_id}`
      : '没有需要删除的消息',
    `保留：安全水位之后仍在流内 ${result.preserved?.entries_beyond_boundary_remaining ?? '–'} 条，` +
    `其中待应用 ${result.preserved?.pending_entries_remaining ?? '–'} 条；身份待核 ${result.preserved?.unconfirmed_entries_remaining ?? '–'} 条`,
  ];
  $('reclaim-result').textContent = lines.join('\n');
  $('reclaim-run').disabled = true;
  planToken = null;
}

export async function previewReclaim() {
  const data = await api('/v1/reclaim/preview');
  renderPreview(data);
  return data;
}

export async function runReclaim() {
  if (!planToken) throw Error('请先预览可回收范围，再确认回收');
  const result = await api('/v1/reclaim', {confirm_token: planToken});
  try { await refreshPanel(); } catch (error) { /* 时间线刷新失败不影响回收结果 */ }
  try { await refreshReclaim(); } catch (error) { /* 范围计数刷新失败不影响结果 */ }
  renderResult(result);
  return result;
}

export async function refreshReclaim() {
  try {
    const data = await api('/v1/reclaim');
    if (data.scope) setStats(data.scope, data.progress);
    const last = data.last_plan;
    if (last && last.status === 'completed' && last.deleted_entries != null) {
      $('reclaim-result').textContent =
        `最近回收 #${last.token.slice(-8)}（水位 ${last.boundary_seq}）：删除 ${last.deleted_entries} 条` +
        (last.executed_at ? ` · ${new Date(last.executed_at).toLocaleString('zh-CN', {timeZone: 'UTC', hour12: false})} UTC` : '');
    }
  } catch (error) {
    // 状态刷新失败不打扰主流程；预览/执行时会展示明确错误。
  }
}

export function bindReclaim(run) {
  $('reclaim-preview').onclick = () => run(async () => {
    const data = await previewReclaim();
    return data;
  });
  $('reclaim-run').onclick = () => run(runReclaim);
}
