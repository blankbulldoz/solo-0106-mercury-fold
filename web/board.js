import {$, notice} from './client.js';
import {bindControls, refreshPanel} from './controls.js';
import {bindReclaim, refreshReclaim} from './reclaim.js';
import {ribbon} from './ribbon.js';

async function run(action) {
  notice('');
  try { await action(); }
  catch (error) { notice(error.message,true); }
}
$('refresh').onclick = () => run(async () => { await refreshPanel(); await ribbon(); await refreshReclaim(); });
$('query').onsubmit = event => { event.preventDefault(); run(ribbon); };
bindControls(run);
bindReclaim(run);
$('refresh').click();
