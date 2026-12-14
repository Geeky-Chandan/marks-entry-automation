/**
 * Side panel: the full UI. The fill flow is the shared controller
 * (../shared/ui.js, same as the popup); this file adds run statistics, the
 * profile/outbox status and Teach mode.
 */
import { createController, formatMs, requestOrigin, send } from '../shared/ui.js';

const $ = (id) => document.getElementById(id);

/* ----------------------------------------------------------- run stats */

function renderStats(run) {
  $('run-stats').hidden = !run;
  if (!run) return;
  $('stat-filled').textContent = String(run.counts.typed + run.counts.saved);
  $('stat-failed').textContent = String(run.counts.failed);
  $('stat-page').textContent = run.page ? `${run.page.page} / ${run.page.of}` : String(run.pagesVisited || '-');
  $('stat-speed').textContent = `${formatMs(run.avgRowMs)} / ${formatMs(run.p95RowMs)}`;
  $('stat-heals').textContent = String(run.counters.heals);
  $('stat-retries').textContent = `${run.counters.retries} · ${run.counters.relogins}`;
  refreshOutbox();
}

/* -------------------------------------------------- profile and outbox */

function renderProfile(summary) {
  if (!summary) return;
  const when = summary.fetchedAt ? new Date(summary.fetchedAt).toLocaleTimeString() : 'never';
  $('profile-info').textContent =
    `${summary.name} (v${summary.version}, ${summary.source}) for ${summary.origin}. Fetched: ${when}.`;
}

let outboxTimer = null;

async function refreshOutbox() {
  clearTimeout(outboxTimer);
  try {
    const stats = await send('OUTBOX_STATS');
    const retry = stats.nextAttemptAt ? `, next try ${new Date(stats.nextAttemptAt).toLocaleTimeString()}` : '';
    const last = (stats.rejected || []).slice(-1)[0];
    const rejected = stats.dropped
      ? ` ${stats.dropped} rejected by the backend${last ? ` (last: ${last.action} for run #${last.runId}: ${last.reason})` : ''}.`
      : '';
    const elsewhere = stats.otherBackend ? ` ${stats.otherBackend} wait for another backend address.` : '';
    $('outbox-info').textContent =
      (stats.pending
        ? `${stats.pending} update(s) waiting${retry}. ${stats.lastError || ''}`
        : `All updates delivered (${stats.delivered} sent).`) +
      rejected +
      elsewhere;
    if (stats.pending) outboxTimer = setTimeout(refreshOutbox, 3000);
  } catch (error) {
    $('outbox-info').textContent = error.message;
  }
}

/* ----------------------------------------------------------- Teach mode */

let grantOrigin = '';

function renderRecording(recording) {
  const active = Boolean(recording) && recording.status === 'recording';
  $('rec-start').hidden = active;
  $('rec-stop').hidden = !active;
  const list = $('rec-steps');
  list.innerHTML = '';
  if (!recording) return;
  recording.steps.forEach((step) => {
    const item = document.createElement('li');
    item.className = step.state;
    item.textContent = `${step.title}${step.optional ? ' (optional)' : ''} - ${step.state}`;
    const found = recording.elements[step.key];
    if (found && found.length) {
      const cands = document.createElement('span');
      cands.className = 'cands';
      cands.textContent = found.slice(0, 3).map((c) => c.candidate).join('  |  ');
      item.appendChild(cands);
    }
    list.appendChild(item);
  });
  $('rec-context').textContent =
    `Origin ${recording.origin}` +
    (recording.portalCode ? ` · sheet code ${recording.portalCode}` : '') +
    (recording.enrollment ? ` · enrollment ${recording.enrollment}` : '') +
    (recording.entryPath ? ` · entry path ${recording.entryPath}` : '');
  $('rec-result').hidden = !Object.keys(recording.elements).length;
}

async function buildJson() {
  try {
    const { spec } = await send('RECORDER_BUILD', { name: $('rec-name').value });
    $('rec-json').value = JSON.stringify(spec, null, 2);
    $('rec-message').textContent = 'Review the JSON; recorded candidates come first, earlier ones stay as fallbacks.';
  } catch (error) {
    $('rec-message').textContent = error.message;
  }
}

async function upload() {
  let spec;
  try {
    spec = JSON.parse($('rec-json').value);
  } catch (error) {
    $('rec-message').textContent = `The profile JSON is not valid: ${error.message}`;
    return;
  }
  try {
    const profile = await send('UPLOAD_PROFILE', { name: $('rec-name').value, notes: $('rec-notes').value, spec });
    $('rec-message').textContent =
      `Uploaded as profile #${profile.id} "${profile.name}" (inactive). An exam cell admin reviews, ` +
      'tests and activates it in the web app.';
  } catch (error) {
    $('rec-message').textContent = error.message;
  }
}

$('rec-start').addEventListener('click', async () => {
  $('rec-grant').hidden = true;
  $('rec-message').textContent = '';
  try {
    renderRecording(await send('RECORDER_START'));
  } catch (error) {
    const match = error.message.match(/work on (\S+) first/);
    grantOrigin = match ? match[1] : '';
    $('rec-grant').hidden = !grantOrigin;
    $('rec-context').textContent = error.message;
  }
});
$('rec-grant').addEventListener('click', async () => {
  if (await requestOrigin(grantOrigin)) {
    $('rec-grant').hidden = true;
    $('rec-context').textContent = `Access to ${grantOrigin} granted. Press Start recording.`;
  }
});
$('rec-stop').addEventListener('click', async () => renderRecording(await send('RECORDER_STOP')));
$('rec-build').addEventListener('click', buildJson);
$('rec-upload').addEventListener('click', upload);

/* --------------------------------------------------------------- wiring */

$('refresh-profile').addEventListener('click', async () => renderProfile(await send('REFRESH_PROFILE')));
$('outbox-flush').addEventListener('click', async () => {
  await send('OUTBOX_FLUSH').catch(() => {});
  refreshOutbox();
});
$('open-options').addEventListener('click', () => chrome.runtime.openOptionsPage());

const controller = createController({
  onRun: renderStats,
  onSignedIn: (info) => {
    renderProfile(info.profile);
    refreshOutbox();
  },
});
$('recheck-tab').addEventListener('click', () => controller.loadTab());

chrome.runtime.onMessage.addListener((message) => {
  if (message && message.type === 'RECORDER_UPDATE') {
    renderRecording(message.recording);
    if (message.recording.status === 'done' && !$('rec-json').value) buildJson();
  }
});

// Follow the person's tab switches so "Portal tab" stays accurate.
chrome.tabs.onActivated.addListener(() => controller.loadTab());

controller.start();
send('RECORDER_STATE')
  .then(({ recording }) => renderRecording(recording))
  .catch(() => {});
