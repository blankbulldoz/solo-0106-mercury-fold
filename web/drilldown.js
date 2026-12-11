import {$, api, lanes, notice} from './client.js';

let state = null;

function show(page) {
  const date = new Date(state.minute * 1000).toISOString().slice(0, 16).replace('T', ' ');
  $('drill-title').textContent = `${state.area} · ${date} 分钟桶`;
  $('drill-status').textContent = `${lanes[page.lane]} · 水位 ${page.water} · 代次 ${page.epoch} · 已列 ${state.count} 条`;
  $('drill-more').disabled = !state.next;
  $('drill').hidden = false;
}

function rows(list, reset) {
  const body = $('drill-rows');
  if (reset) body.replaceChildren();
  for (const row of list) {
    const tr = body.insertRow();
    tr.insertCell().textContent = row.sample;
    tr.insertCell().textContent = row.rev;
    tr.insertCell().textContent = row.units;
  }
}

export async function drill(area, minute, at) {
  notice('');
  try {
    const params = new URLSearchParams({area, minute, limit: 25});
    if (at) params.set('at', at);
    const first = await api(`/v1/bucket/samples?${params}`);
    state = {area, minute, next: first.next, water: first.water, count: first.rows.length};
    rows(first.rows, true);
    show(first);
    if (!first.rows.length) notice('该水位下桶内没有有效采样');
  } catch (error) {
    notice(error.message, true);
  }
}

export function bindDrill() {
  $('drill-close').onclick = () => {
    $('drill').hidden = true;
    state = null;
  };
  $('drill-more').onclick = async () => {
    if (!state?.next) return;
    notice('');
    try {
      const page = await api(`/v1/bucket/samples?page=${encodeURIComponent(state.next)}`);
      state.next = page.next;
      state.count += page.rows.length;
      rows(page.rows, false);
      show(page);
    } catch (error) {
      const body = error.body;
      if (body?.code === 'water_pending') {
        notice(`候选账尚未到水位（当前 ${body.water} / 需要 ${body.required}），追平后可用原页标重试`, true);
      } else {
        notice(error.message, true);
      }
    }
  };
}
