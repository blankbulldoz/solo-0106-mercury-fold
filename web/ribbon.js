import {$, api, lanes, seconds} from './client.js';

export async function ribbon() {
  const form = new FormData($('query'));
  const query = new URLSearchParams({start:seconds(form.get('start')),end:seconds(form.get('end'))});
  for (const key of ['area','at']) if (form.get(key)) query.set(key,form.get(key));
  const result = await api(`/v1/buckets?${query}`);
  const used = Object.values(result.area_lanes || {});
  const sides = used.length ? [...new Set(used)].map(name => lanes[name]).join('+') : lanes[result.lane];
  $('waterline').textContent = `${sides} · 水位 ${result.water} · 代次 ${result.epoch} · ${result.buckets.length} 条`;
  $('rows').replaceChildren();
  $('bars').replaceChildren();
  if (!result.buckets.length) {
    const empty = document.createElement('span');
    empty.textContent = '所选区间内没有有效样本';
    $('bars').append(empty);
  }
  const max = result.buckets.reduce((peak,row) => Math.max(peak,Math.abs(row.total)),1);
  for (const row of result.buckets) {
    const date = new Date(row.minute * 1000).toISOString().slice(0,16).replace('T',' ');
    const tr = $('rows').insertRow();
    for (const value of [date,row.area,row.n,row.total,lanes[result.area_lanes?.[row.area]] || '—']) tr.insertCell().textContent = value;
    const bar = document.createElement('div');
    bar.className = row.total < 0 ? 'bar negative' : 'bar';
    bar.style.height = `${Math.max(3,Math.abs(row.total) / max * 76)}px`;
    bar.title = `${date} · ${row.area} · ${row.total}`;
    $('bars').append(bar);
  }
}
