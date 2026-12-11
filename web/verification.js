import {$, api, notice} from './client.js';

const stateLabels = {
  running: '未完成',
  different: '已发现差异',
  passed: '整份通过',
};

export function renderVerification(run) {
  const state = $('verify-state');
  const detail = $('verify-detail');
  const fill = $('verify-fill');
  if (!run) {
    state.textContent = '尚未开始';
    state.className = 'verify-badge';
    detail.textContent = '接班后可从已提交进度继续，始终核对同一水位。';
    fill.style.width = '0%';
    $('verify-resume').disabled = true;
    return;
  }
  state.textContent = `${stateLabels[run.status]} · 核验 #${run.id}`;
  state.className = `verify-badge ${run.status}`;
  const {checked, total, last_area, last_minute} = run.progress;
  const pct = total ? Math.round(checked / total * 100) : 100;
  fill.style.width = `${pct}%`;
  $('verify-resume').disabled = run.status !== 'running';
  if (run.status === 'different') {
    detail.textContent = `停在第 ${checked} 个桶 · 差异 ${JSON.stringify(run.mismatch)}`;
  } else if (run.status === 'passed') {
    detail.textContent = `覆盖 ${checked}/${total} 桶 · 凭据 #${run.certificate_id} · 水位 ${run.water}`;
  } else {
    const anchor = last_area === null ? '尚未取桶' : `${last_area} @ ${new Date(last_minute * 1000).toISOString().slice(11, 16)}`;
    detail.textContent = `已核 ${checked}/${total} 桶（${pct}%）· 进度点 ${anchor} · 冻结水位 ${run.water}`;
  }
}

async function refresh() {
  renderVerification(await api('/v1/verifications'));
}

export function bindVerification(run) {
  $('verify-form').onsubmit = async event => {
    event.preventDefault();
    const entry = new FormData(event.target);
    const body = {at: Number(entry.get('at')), batch: Number(entry.get('batch'))};
    try {
      const started = await api('/v1/verifications', body);
      renderVerification(started);
      notice(`核验 #${started.id} 已推进：${started.status}`);
    } catch (error) {
      notice(error.message, true);
      await refresh();
    }
  };
  $('verify-resume').onclick = async () => {
    const current = await api('/v1/verifications');
    if (!current || current.status !== 'running') return;
    const batch = Number(new FormData($('verify-form')).get('batch'));
    try {
      renderVerification(await api('/v1/verifications', {run: current.id, batch}));
    } catch (error) {
      notice(error.message, true);
    }
  };
  renderVerification(run);
}
