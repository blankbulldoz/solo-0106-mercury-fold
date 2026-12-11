export const $ = id => document.getElementById(id);
export const lanes = {journal: '原始账', rollup: '滚算账'};
const errors = {stale_revision:'当前修订已经推进',token_reused:'令牌已绑定另一笔写入',nothing_to_withdraw:'这个样本当前没有有效值',water_pending:'选定读源尚未到达所需水位',certificate_too_old:'核验线离当前写入过远，请重新核验',certificate_required:'请核验当前读路代次',edition_changed:'设置已更新，请刷新后重试',route_changed:'读路已改变，请刷新后重试',minute_edges_required:'请使用整分钟作为边界',invalid_identifier:'标识只支持字母、数字、点、短横线和下划线',invalid_integer:'数值或时间超出范围',storage_unavailable:'存储暂不可用'};
export async function api(path, body) {
  const options = body === undefined ? {} : {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)};
  const response = await fetch(path, options);
  const result = await response.json();
  if (!response.ok) {
    const error = new Error(errors[result.code] || `请求失败（${response.status}）`);
    error.payload = result;
    if (result.code === 'water_pending') {
      const waited = result.waited_ms != null ? `，已等 ${result.waited_ms} ms` : '（未等候）';
      error.message += `：${lanes[result.lane] || result.lane}可读水位 ${result.water} / 所需 ${result.required}${waited}`;
    }
    throw error;
  }
  return result;
}
export function notice(text, error=false) {
  $('notice').textContent = text;
  $('notice').classList.toggle('error', error);
}
export function seconds(value) {
  return Date.parse(value + 'Z') / 1000;
}
