import {$, api, lanes, notice, seconds} from './client.js';

let panel;
export async function refreshPanel() {
  panel = await api('/v1/panel');
  const route = panel.route;
  $('source-water').textContent = panel.source_water;
  $('sent-water').textContent = `发放水位 ${panel.sent_water}`;
  $('rollup-water').textContent = panel.rollup_water;
  $('lag').textContent = `应用差额 ${panel.source_water - panel.rollup_water} · 重投 ${panel.duplicates} · 合并 ${panel.merge_count}`;
  $('lane').textContent = lanes[route.lane];
  $('epoch').textContent = `读路代次 ${route.epoch} · 设置版本 ${route.edition}`;
  const settings = $('reload').elements;
  settings.query_delay_ms.value = route.query_delay_ms;
  settings.max_lag.value = route.max_lag;
  settings.hold.checked = route.hold;
  const proof = panel.last_proof;
  $('proof').textContent = proof ? `水位 ${proof.water} · ${proof.passed ? '两侧一致' : proof.details.status === 'pending' ? '候选尚未到线' : '发现差异'} · 核验 #${proof.id}` : '还没有核验记录';
  $('switch').disabled = !proof?.passed || proof.epoch !== route.epoch;
  const labels = {proof:'核对水位',switch:'读源换接',reload:'热重载',merge:'重复采样合并'};
  $('timeline').replaceChildren(...panel.timeline.map(item => {
    const li = document.createElement('li');
    const label = document.createElement('span');
    const time = document.createElement('time');
    label.textContent = `${labels[item.kind]} · ${item.details.water ?? item.details.new?.edition ?? '—'}`;
    time.textContent = new Date(item.made_at).toLocaleTimeString('zh-CN', {timeZone:'UTC',hour12:false});
    li.append(label,time);
    return li;
  }));
}
export async function bindControls(run) {
  $('prove').onclick = () => run(async () => {
    const water = Math.min(panel.source_water,panel.rollup_water);
    await api('/v1/proofs',{at:water});
    await refreshPanel();
  });
  $('switch').onclick = () => run(async () => {
    const lane = panel.route.lane === 'journal' ? 'rollup' : 'journal';
    await api('/v1/route',{lane,epoch:panel.route.epoch,certificate:panel.last_proof.id});
    notice(`读源已换接至${lanes[lane]}`);
    await refreshPanel();
  });
  $('reload').onsubmit = event => {
    event.preventDefault();
    run(async () => {
      const entry = event.target.elements;
      await api('/v1/reload',{edition:panel.route.edition,query_delay_ms:Number(entry.query_delay_ms.value),max_lag:Number(entry.max_lag.value),hold:entry.hold.checked});
      await refreshPanel();
      notice('运行设定已生效');
    });
  };
  const form = $('revision');
  $('sample').onclick = () => {
    const id = `demo-${Date.now()}`;
    Object.assign(form.elements.sample,{value:id});
    Object.assign(form.elements.token,{value:id});
    form.elements.area.value = 'estuary';
    form.elements.second.value = '2026-01-01T00:02:10';
    form.elements.units.value = '25';
    form.elements.expect.value = '0';
    form.elements.withdraw.checked = false;
  };
  form.onsubmit = event => {
    event.preventDefault();
    run(async () => {
      const data = new FormData(form);
      const units = data.has('withdraw') ? null : data.get('units');
      if (units === '') throw Error('请输入单位数或选择撤回');
      const receipt = await api('/v1/revisions',{sample:data.get('sample'),token:data.get('token'),expect:Number(data.get('expect')),area:data.get('area'),second:seconds(data.get('second')),units:units === null ? null : Number(units)});
      await refreshPanel();
      notice(`${receipt.replay ? '原回执' : '写入成功'} · 水位 ${receipt.seq} · 修订 ${receipt.rev}`);
    });
  };
  const mergeForm = $('merge');
  mergeForm.onsubmit = event => {
    event.preventDefault();
    run(async () => {
      const data = new FormData(mergeForm);
      const rawUnits = data.get('units');
      const units = data.has('withdraw') || rawUnits === '' ? null : Number(rawUnits);
      const receipt = await api('/v1/merges', {
        token: data.get('token'), primary: data.get('primary'), secondary: data.get('secondary'),
        primary_rev: Number(data.get('primary_rev')), secondary_rev: Number(data.get('secondary_rev')),
        area: data.get('area'), second: seconds(data.get('second')), units
      });
      await refreshPanel();
      notice(`${receipt.replay ? '原合并回执' : '合并成功'} · 水位 ${receipt.seq} · 主号修订 ${receipt.rev} · ${receipt.primary} 吸收 ${receipt.secondary}`);
    });
  };
}
