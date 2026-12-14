/**
 * Shared UI controller for the popup (compact launcher) and the side panel
 * (full UI). Both pages use the same element ids for the common parts - sign
 * in, current tab, batch picker, progress, log, run controls, post-fill
 * panel - and this module wires whichever of them a page contains.
 *
 * Pure presentation: every action is a message to the service worker, and
 * the run view is rebuilt from RUN_STATE / RUN_UPDATE, so closing and
 * reopening the popup mid-run shows exactly where the run is.
 */

const DEFAULT_API = 'http://localhost:8000';

/**
 * Message the service worker; retries while an idle worker wakes up. A refusal
 * rejects with an Error that carries the worker's `code` (e.g.
 * SHEET_UNVERIFIED, RUN_OPEN_ELSEWHERE) and `details`.
 */
export function send(type, payload = {}, retries = 2) {
  return new Promise((resolve, reject) => {
    chrome.runtime.sendMessage({ type, payload }, (response) => {
      if (chrome.runtime.lastError) {
        if (retries > 0) {
          setTimeout(() => send(type, payload, retries - 1).then(resolve, reject), 180);
          return;
        }
        reject(new Error(chrome.runtime.lastError.message));
        return;
      }
      if (!response) {
        reject(new Error('The background worker did not respond.'));
        return;
      }
      if (!response.success) {
        const error = new Error(response.error);
        error.code = response.code || null;
        error.details = response.details || null;
        reject(error);
        return;
      }
      resolve(response.data);
    });
  });
}

/** Ask Chrome for access to a portal origin. Must run inside a click handler. */
export async function requestOrigin(origin) {
  if (!origin) return false;
  return chrome.permissions.request({ origins: [origin.replace(/\/+$/, '') + '/*'] });
}

const PHASE_TEXT = {
  filling: 'Filling',
  navigating: 'Opening the next page',
  paused: 'Paused',
  filled: 'Filled - waiting for your review and submit',
  finished: 'Finished',
};

export function formatMs(ms) {
  if (ms === null || ms === undefined) return '-';
  return ms >= 1000 ? `${(ms / 1000).toFixed(1)} s` : `${ms} ms`;
}

/**
 * Wire a page. Elements are looked up by id; anything a page does not have is
 * skipped.
 *
 * @param {{onSignedIn?: Function, onRun?: Function}} [hooks]
 */
export function createController(hooks = {}) {
  const $ = (id) => document.getElementById(id);
  const el = {
    headSub: $('head-sub'),
    signOut: $('sign-out'),
    viewAuth: $('view-auth'),
    viewMain: $('view-main'),
    email: $('email'),
    password: $('password'),
    apiBase: $('api-base'),
    signIn: $('sign-in'),
    useDemo: $('use-demo'),
    tabPanel: $('tab-panel'),
    tabStatus: $('tab-status'),
    grantPortal: $('grant-portal'),
    batch: $('batch'),
    batchHint: $('batch-hint'),
    fill: $('fill'),
    progressWrap: $('progress-wrap'),
    bar: $('bar'),
    progressText: $('progress-text'),
    runStatus: $('run-status'),
    runControls: $('run-controls'),
    pause: $('pause'),
    resume: $('resume'),
    cancel: $('cancel'),
    log: $('log'),
    postFill: $('post-fill'),
    reference: $('reference'),
    readRef: $('read-ref'),
    finish: $('finish'),
    abandon: $('abandon'),
    error: $('error'),
  };

  let tabReady = false;
  let run = null;
  let grantOrigin = '';

  /* ------------------------------------------------------------ render */

  function showError(message) {
    if (!el.error) return;
    el.error.textContent = message || '';
    el.error.hidden = !message;
  }

  /** Ask the person to confirm something the extension cannot check itself. */
  function askConfirm(message, label, onYes) {
    let box = document.getElementById('confirm-box');
    if (!box) {
      box = document.createElement('div');
      box.id = 'confirm-box';
      box.className = 'confirm';
      box.innerHTML =
        '<p class="confirm-text"></p><div class="controls">' +
        '<button type="button" class="primary" data-act="yes"></button>' +
        '<button type="button" class="ghost" data-act="no">Cancel</button></div>';
      if (el.error && el.error.parentNode) el.error.parentNode.insertBefore(box, el.error);
      else document.body.appendChild(box);
    }
    box.querySelector('.confirm-text').textContent = message;
    const yes = box.querySelector('[data-act="yes"]');
    yes.textContent = label;
    yes.onclick = () => {
      box.hidden = true;
      onYes();
    };
    box.querySelector('[data-act="no"]').onclick = () => {
      box.hidden = true;
    };
    box.hidden = false;
  }

  function hideConfirm() {
    const box = document.getElementById('confirm-box');
    if (box) box.hidden = true;
  }

  /**
   * Errors the person can resolve here: a sheet the extension cannot verify
   * (confirm it, then retry with `confirmSheet`), or a run left open on the
   * backend that this browser does not know (close it).
   */
  function offerFix(error, retry) {
    if (error.code === 'SHEET_UNVERIFIED' && retry) {
      askConfirm(error.message, 'This is the right sheet - continue', () => retry({ confirmSheet: true }));
      return true;
    }
    if (error.code === 'RUN_OPEN_ELSEWHERE' && error.details && error.details.runId) {
      const runId = error.details.runId;
      askConfirm(error.message, `Close run #${runId}`, async () => {
        const closed = await control('FINISH_RUN', { runId, status: 'CANCELLED' });
        if (closed) showError(`Run #${runId} closed. Press Fill again to start a new run.`);
      });
      return true;
    }
    return false;
  }

  function addLog(entry) {
    if (!el.log || !entry) return;
    const item = document.createElement('li');
    item.textContent = entry.text;
    if (entry.tone) item.className = entry.tone;
    el.log.appendChild(item);
    el.log.scrollTop = el.log.scrollHeight;
  }

  function runOpen() {
    return Boolean(run) && ['filling', 'navigating', 'paused', 'filled'].includes(run.phase);
  }

  function updateFillState() {
    if (el.fill) el.fill.disabled = !tabReady || !el.batch || !el.batch.value || runOpen();
  }

  function renderRun(next) {
    run = next;
    const active = runOpen();
    if (el.progressWrap) el.progressWrap.hidden = !run;
    if (run) {
      const percent = run.total ? Math.round((run.done / run.total) * 100) : 0;
      if (el.bar) {
        el.bar.style.width = `${percent}%`;
        el.bar.dataset.phase = run.phase;
      }
      if (el.progressText) {
        const page = run.page ? ` · page ${run.page.page} of ${run.page.of}` : '';
        el.progressText.textContent = `${run.done} of ${run.total} records${page}`;
      }
    }
    if (el.runStatus) {
      el.runStatus.hidden = !run;
      if (run) {
        const text = run.closedRemotely
          ? `Closed in the web app (${String(run.finalStatus || '').toLowerCase()})`
          : PHASE_TEXT[run.phase] || run.phase;
        el.runStatus.textContent =
          `Run #${run.runId} · ${text}` + (run.pause ? `: ${run.pause.reason}` : '');
        el.runStatus.className = `run-status ${run.phase}`;
      }
    }
    if (el.runControls) el.runControls.hidden = !active || run.phase === 'filled';
    if (el.pause) el.pause.hidden = !(run && ['filling', 'navigating'].includes(run.phase));
    if (el.resume) el.resume.hidden = !(run && run.phase === 'paused');
    if (el.postFill) el.postFill.hidden = !(run && run.phase === 'filled');
    updateFillState();
    if (hooks.onRun) hooks.onRun(run);
  }

  function showAuth() {
    if (el.viewAuth) el.viewAuth.hidden = false;
    if (el.viewMain) el.viewMain.hidden = true;
    if (el.signOut) el.signOut.hidden = true;
    if (el.headSub) el.headSub.textContent = 'Not signed in';
  }

  async function showMain(info) {
    if (el.viewAuth) el.viewAuth.hidden = true;
    if (el.viewMain) el.viewMain.hidden = false;
    if (el.signOut) el.signOut.hidden = false;
    if (el.headSub) el.headSub.textContent = `${info.user.name} · ${info.user.role}`;
    await Promise.all([loadTab(), loadBatches(), loadRun()]);
    if (hooks.onSignedIn) hooks.onSignedIn(info);
  }

  /* ------------------------------------------------------------- loads */

  async function loadTab() {
    if (!el.tabStatus) return;
    try {
      const info = await send('INSPECT_TAB');
      tabReady = Boolean(info.ready);
      grantOrigin = info.origin || '';
      if (el.grantPortal) el.grantPortal.hidden = !info.needsPermission;
      if (el.tabPanel) el.tabPanel.className = `panel ${tabReady ? 'ok' : 'bad'}`;
      const page = info.page ? ` (page ${info.page.page} of ${info.page.of})` : '';
      el.tabStatus.textContent = tabReady
        ? `Mark sheet ${info.portalCode || '(unknown)'} — ${info.rowCount} student rows found${page}.`
        : info.reason || 'Not a portal page.';
    } catch (error) {
      tabReady = false;
      if (el.tabPanel) el.tabPanel.className = 'panel bad';
      el.tabStatus.textContent = error.message;
    }
    updateFillState();
  }

  async function loadBatches() {
    if (!el.batch) return;
    el.batch.innerHTML = '';
    try {
      const [{ batches }, stored] = await Promise.all([
        send('LIST_BATCHES'),
        chrome.storage.local.get(['lastBatchId']),
      ]);
      if (!batches.length) {
        const option = document.createElement('option');
        option.textContent = 'No approved batches';
        option.value = '';
        el.batch.appendChild(option);
        if (el.batchHint) {
          el.batchHint.textContent =
            'Approve a batch in the web app first. The extension cannot fill marks that no one has approved.';
        }
        return;
      }
      batches.forEach((batch) => {
        const option = document.createElement('option');
        option.value = batch.id;
        option.textContent = `#${batch.id} · ${batch.course_code} ${batch.exam_type}`;
        option.dataset.hint =
          `${batch.counts.ready} ready · ${batch.counts.absent} absent · ` +
          `status ${batch.status.replace(/_/g, ' ').toLowerCase()}`;
        el.batch.appendChild(option);
      });
      if (stored.lastBatchId && batches.some((b) => b.id === stored.lastBatchId)) {
        el.batch.value = String(stored.lastBatchId);
      }
      onBatchChange();
    } catch (error) {
      showError(error.message);
    } finally {
      updateFillState();
    }
  }

  async function loadRun() {
    const { run: current } = await send('RUN_STATE');
    if (el.log) {
      el.log.innerHTML = '';
      ((current && current.log) || []).forEach(addLog);
    }
    renderRun(current);
  }

  function onBatchChange() {
    const option = el.batch.selectedOptions[0];
    if (el.batchHint) el.batchHint.textContent = (option && option.dataset.hint) || '';
    if (el.batch.value) send('SELECT_BATCH', { batchId: Number(el.batch.value) }).catch(() => {});
    updateFillState();
  }

  /* ----------------------------------------------------------- actions */

  async function doSignIn() {
    showError('');
    const email = el.email.value.trim();
    const password = el.password.value;
    if (!email || !password) {
      showError('Enter both your email and password.');
      return;
    }
    el.signIn.disabled = true;
    el.signIn.textContent = 'Signing in…';
    try {
      await send('SIGN_IN', {
        email,
        password,
        apiBase: (el.apiBase && el.apiBase.value.trim()) || DEFAULT_API,
      });
      await showMain(await send('STATUS'));
    } catch (error) {
      showError(error.message);
    } finally {
      el.signIn.disabled = false;
      el.signIn.textContent = 'Sign in';
    }
  }

  async function useDemo() {
    showError('');
    // Demo accounts exist only when the server runs with demo data.
    try {
      await send('SET_API_BASE', { apiBase: (el.apiBase && el.apiBase.value.trim()) || DEFAULT_API });
      const accounts = (await send('DEMO_ACCOUNTS')) || [];
      const account = accounts.find((a) => /faculty/i.test(a.label)) || accounts[0];
      if (!account) {
        showError('This server has no demo accounts. Sign in with your own account.');
        return;
      }
      el.email.value = account.email;
      el.password.value = account.password;
    } catch (error) {
      showError(error.message);
    }
  }

  async function doFill(extra = {}) {
    showError('');
    hideConfirm();
    if (el.log) el.log.innerHTML = '';
    el.fill.disabled = true;
    el.fill.textContent = 'Starting…';
    try {
      await send('FILL_TAB', { batchId: Number(el.batch.value), ...extra });
    } catch (error) {
      if (!offerFix(error, (more) => doFill(more))) showError(error.message);
    } finally {
      el.fill.textContent = 'Fill this portal page';
      updateFillState();
    }
  }

  /** Run a control message, surfacing errors instead of throwing. */
  async function control(type, payload) {
    showError('');
    try {
      return await send(type, payload);
    } catch (error) {
      showError(error.message);
      return null;
    }
  }

  async function doResume(extra = {}) {
    showError('');
    hideConfirm();
    try {
      await send('RESUME_RUN', extra);
    } catch (error) {
      if (!offerFix(error, (more) => doResume(more))) showError(error.message);
    }
  }

  async function doFinish(status) {
    if (!run) return;
    const done = await control('FINISH_RUN', {
      runId: run.runId,
      status,
      portalReference: status === 'COMPLETED' && el.reference ? el.reference.value.trim() : '',
    });
    if (done) await loadBatches();
  }

  async function doReadReference() {
    showError('');
    try {
      const info = await send('READ_REFERENCE');
      if (info.reference) {
        el.reference.value = info.reference;
      } else {
        showError(
          info.onConfirmPage
            ? 'Still on the confirmation page. Click Final Submit there first.'
            : 'No acknowledgement reference on this page yet.',
        );
      }
    } catch (error) {
      showError(error.message);
    }
  }

  /* ------------------------------------------------------------ wiring */

  const on = (node, event, fn) => node && node.addEventListener(event, fn);
  on(el.signIn, 'click', doSignIn);
  on(el.password, 'keydown', (e) => {
    if (e.key === 'Enter') doSignIn();
  });
  on(el.useDemo, 'click', useDemo);
  on(el.grantPortal, 'click', async () => {
    const origin = grantOrigin || (await send('PORTAL_ACCESS')).origin;
    if (await requestOrigin(origin)) await loadTab();
    else showError(`Without access to ${origin} the extension cannot fill the portal.`);
  });
  on(el.signOut, 'click', async () => {
    await send('SIGN_OUT');
    showAuth();
  });
  on(el.batch, 'change', onBatchChange);
  on(el.fill, 'click', () => doFill());
  on(el.pause, 'click', () => control('PAUSE_RUN'));
  on(el.resume, 'click', () => doResume());
  on(el.cancel, 'click', () => control('CANCEL_RUN'));
  on(el.readRef, 'click', doReadReference);
  on(el.finish, 'click', () => doFinish('COMPLETED'));
  on(el.abandon, 'click', () => doFinish('CANCELLED'));

  chrome.runtime.onMessage.addListener((message) => {
    if (message && message.type === 'RUN_UPDATE') {
      addLog(message.entry);
      renderRun(message.run);
    }
  });

  async function start() {
    // Show the sign-in form straight away so the page is never blank while the
    // service worker wakes up; switch to the work view if a session exists.
    showAuth();
    try {
      const info = await send('STATUS');
      if (info.apiBase && el.apiBase) el.apiBase.value = info.apiBase;
      if (info.signedIn) await showMain(info);
    } catch (error) {
      showAuth();
      showError(error.message);
    }
  }

  return { start, showError, loadTab, loadRun };
}
