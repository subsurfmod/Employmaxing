/* Employmaxing v2.0 — Local Career Decision Centre Controller (GPL-3.0) */
let STATE = {
  onboarding: null,
  mailCfg: null,
  selectedProvider: 'thunderbird',
  wizardFiles: { resume: null, linkedin: null },
  initialRouted: false,
  dashboard: null,
  analytics: null,
  integrations: null,
  employers: [],
  sources: [],
  sourceRuns: [],
  facts: [],
  factFilter: 'all',
  portfolio: [],
  jobs: [],
  jobFilter: 'all',
  emails: [],
  emailFilter: 'all',
  forms: [],
  browserCdpAvailable: false,
  detectedBrowser: '',
  formResults: {},
};

function toast(msg) {
  const el = document.getElementById('toast');
  if (!el) return;
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(window._toastTimer);
  window._toastTimer = setTimeout(() => el.classList.remove('show'), 4500);
}

function esc(str) {
  return String(str ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function safeUrl(u) {
  const s = String(u || '').trim();
  if (!s) return '';
  if (/^https?:\/\//i.test(s) || s.startsWith('/')) return s;
  return 'https://' + s;
}

function setInlineResult(elId, kind, html) {
  const el = document.getElementById(elId);
  if (!el) return;
  el.innerHTML = html ? `<div class="inline-result ${kind}">${html}</div>` : '';
}

function copyText(txt) {
  navigator.clipboard.writeText(txt).then(() => toast('Copied to clipboard!'));
}

function fileToBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const res = String(reader.result || '');
      resolve(res.includes(',') ? res.split(',')[1] : res);
    };
    reader.onerror = () => reject(new Error('Could not read selected file.'));
    reader.readAsDataURL(file);
  });
}

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { 'Content-Type': 'application/json', ...(opts.headers || {}) },
    ...opts,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

function switchView(viewName) {
  document.querySelectorAll('.view-section').forEach(s => s.classList.remove('active'));
  document.querySelectorAll('.nav-btn').forEach(b => b.classList.remove('active'));
  const target = document.getElementById(`view-${viewName}`);
  const btn = document.querySelector(`.nav-btn[data-view="${viewName}"]`);
  if (target) target.classList.add('active');
  if (btn) btn.classList.add('active');
}

document.querySelectorAll('.nav-btn').forEach(btn => {
  btn.addEventListener('click', () => switchView(btn.dataset.view));
});

window.addEventListener('message', (ev) => {
  if (ev.data && ev.data.type === 'employmaxing_oauth_ok') {
    toast(`Connected ${ev.data.provider.toUpperCase()} (${ev.data.email}) via OAuth2!`);
    refreshAll();
  }
});

async function createBackupNow() {
  try {
    const res = await api('/api/backup', { method: 'POST', body: '{}' });
    toast(`Backup saved: ${res.backup_path} (${Math.round(res.size_bytes / 1024)} KB)`);
  } catch (e) { toast(`Backup error: ${e.message}`); }
}

/* ==================== FIRST-TIME SETUP WIZARD ==================== */

function goWizardStep(stepNum) {
  document.querySelectorAll('.wizard-panel').forEach(p => p.classList.remove('active'));
  const panel = document.getElementById(`wizard-step-${stepNum}`);
  if (panel) panel.classList.add('active');
  document.querySelectorAll('#wizard-stepper .step-pill').forEach(pill => {
    const n = parseInt(pill.dataset.step, 10);
    pill.classList.remove('active', 'done');
    if (n === stepNum) pill.classList.add('active');
    else if (n < stepNum) pill.classList.add('done');
  });
}

function handleFilePick(input, kind) {
  const file = input.files && input.files[0];
  if (!file) return;
  STATE.wizardFiles[kind] = file;
  const lbl = document.getElementById(kind === 'resume' ? 'dz-resume-label' : 'dz-linkedin-label');
  if (lbl) lbl.innerHTML = `<span class="tag tag-lime">SELECTED: ${esc(file.name)} (${Math.round(file.size / 1024)} KB)</span>`;
}

['dz-resume', 'dz-linkedin'].forEach((id) => {
  const dz = document.getElementById(id);
  if (!dz) return;
  const kind = id === 'dz-resume' ? 'resume' : 'linkedin';
  dz.addEventListener('dragover', (e) => { e.preventDefault(); dz.classList.add('dragover'); });
  dz.addEventListener('dragleave', () => dz.classList.remove('dragover'));
  dz.addEventListener('drop', (e) => {
    e.preventDefault();
    dz.classList.remove('dragover');
    const file = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
    if (file) {
      STATE.wizardFiles[kind] = file;
      const lbl = document.getElementById(kind === 'resume' ? 'dz-resume-label' : 'dz-linkedin-label');
      lbl.innerHTML = `<span class="tag tag-lime">DROPPED: ${esc(file.name)} (${Math.round(file.size / 1024)} KB)</span>`;
    }
  });
});

function populateWizardStep2(defaults, facts) {
  if (!defaults) return;
  const setVal = (id, v) => { const el = document.getElementById(id); if (el && v !== undefined && v !== null && v !== '') el.value = v; };
  setVal('w2-name', defaults.full_name);
  setVal('w2-email', defaults.email);
  setVal('w2-phone', defaults.phone);
  setVal('w2-city', defaults.city);
  setVal('w2-country', defaults.country);
  setVal('w2-linkedin', defaults.linkedin);
  setVal('w2-github', defaults.github);
  setVal('w2-website', defaults.website);
  setVal('w2-roles', defaults.target_roles);
  setVal('w2-loc-pref', defaults.location_pref);
  setVal('w2-salary', defaults.min_salary);
  setVal('w2-salary-currency', defaults.salary_currency);
  setVal('w2-dealbreakers', defaults.dealbreakers);
  setVal('w2-work-auth', defaults.work_auth || 'unknown');
  setVal('w2-sponsorship', defaults.sponsorship || 'unknown');
  setVal('w2-notice', defaults.notice_period);

  const preview = document.getElementById('wiz-facts-preview');
  if (preview && facts && facts.length) {
    const top = facts.slice(0, 8);
    preview.innerHTML = `
      <div style="font-weight:900;text-transform:uppercase;font-size:0.82rem;margin-bottom:6px;">Extracted Facts (${facts.length} total — pending until approved):</div>
      <div style="display:flex;flex-wrap:wrap;gap:6px;">
        ${top.map(f => `<span class="tag ${f.consent_status === 'approved' ? 'tag-lime' : 'tag-yellow'}">${esc(f.fact_key)}: ${esc(String(f.fact_value).slice(0, 36))}</span>`).join('')}
        ${facts.length > 8 ? `<span class="tag tag-black">+${facts.length - 8} more</span>` : ''}
      </div>
    `;
  }
}

async function wizardExtractStep1() {
  toast('Extracting candidate facts with provenance...');
  try {
    const payload = {
      linkedin_url: document.getElementById('wiz-linkedin-url').value.trim(),
      github: document.getElementById('wiz-github').value.trim(),
      website: document.getElementById('wiz-website').value.trim(),
      resume_text: document.getElementById('wiz-resume-text').value.trim(),
    };
    if (STATE.wizardFiles.resume) {
      payload.resume_filename = STATE.wizardFiles.resume.name;
      payload.resume_b64 = await fileToBase64(STATE.wizardFiles.resume);
    }
    if (STATE.wizardFiles.linkedin) {
      payload.linkedin_filename = STATE.wizardFiles.linkedin.name;
      payload.linkedin_b64 = await fileToBase64(STATE.wizardFiles.linkedin);
    }
    const res = await api('/api/onboarding/upload-and-extract', { method: 'POST', body: JSON.stringify(payload) });
    populateWizardStep2(res.onboarding.defaults, res.facts);
    const warnings = (res.extracted && res.extracted.resume && res.extracted.resume.warnings) || [];
    document.getElementById('wiz-extract-banner').innerHTML = `
      <div class="banner ${warnings.length ? 'warn' : 'ok'}">
        <span>EXTRACTED ${(res.facts || []).length} FACT(S)! ${warnings.length ? esc(warnings.join(' ')) : 'Confirm your details below — unanswered eligibility fields safely remain unknown.'}</span>
      </div>
    `;
    goWizardStep(2);
    refreshAll();
  } catch (e) { toast(`Extract error: ${e.message}`); }
}

async function wizardSaveStep2() {
  try {
    const payload = {
      full_name: document.getElementById('w2-name').value.trim(),
      email: document.getElementById('w2-email').value.trim(),
      phone: document.getElementById('w2-phone').value.trim(),
      city: document.getElementById('w2-city').value.trim(),
      country: document.getElementById('w2-country').value.trim(),
      linkedin: document.getElementById('w2-linkedin').value.trim(),
      github: document.getElementById('w2-github').value.trim(),
      website: document.getElementById('w2-website').value.trim(),
      target_roles: document.getElementById('w2-roles').value.trim(),
      location_pref: document.getElementById('w2-loc-pref').value,
      min_salary: document.getElementById('w2-salary').value.trim(),
      salary_currency: document.getElementById('w2-salary-currency').value.trim(),
      dealbreakers: document.getElementById('w2-dealbreakers').value.trim(),
      work_auth: document.getElementById('w2-work-auth').value,
      sponsorship: document.getElementById('w2-sponsorship').value,
      notice_period: document.getElementById('w2-notice').value.trim(),
      eeo_default: document.getElementById('w2-eeo').value.trim(),
      approve_all_extracted: document.getElementById('w2-approve-all').checked,
    };
    const res = await api('/api/onboarding/complete', { method: 'POST', body: JSON.stringify(payload) });
    toast(`Created Profile Snapshot ${res.profile_version_id}!`);
    goWizardStep(3);
    refreshAll();
  } catch (e) { toast(`Save error: ${e.message}`); }
}

/* ==================== SINGLE-PROVIDER MAIL CONNECTOR ==================== */

const MAIL_PROVIDERS = [
  { id: 'thunderbird', name: 'Thunderbird ★', sub: 'Zero API Keys (Gmail/Outlook 2FA)' },
  { id: 'google', name: 'Google', sub: 'Gmail API OAuth2' },
  { id: 'microsoft', name: 'Microsoft', sub: 'Outlook Graph OAuth2' },
  { id: 'yahoo', name: 'Yahoo', sub: 'Yahoo OAuth2 / 2FA' },
  { id: 'proton', name: 'Proton', sub: 'Proton Mail Bridge' },
  { id: 'custom_api', name: 'Custom API', sub: 'Resend / Postmark / REST' },
];

function selectMailProvider(pid) {
  STATE.selectedProvider = pid;
  renderSingleProviderWidgets();
}

function renderSingleProviderHTML(prefix) {
  const cfg = STATE.mailCfg || {};
  const activeProv = cfg.configured ? cfg.provider : null;
  const sel = STATE.selectedProvider || activeProv || 'thunderbird';
  const redir = (cfg.redirect_uris || {});
  const tb = cfg.thunderbird || {};
  const readyMap = cfg.oauth_ready || {};

  let html = activeProv ? `
    <div class="banner ok" style="margin-bottom:14px;">
      <span>ACTIVE PROVIDER: <strong>${esc(activeProv.toUpperCase())}</strong> ${cfg.email ? `(${esc(cfg.email)})` : ''}</span>
      <button class="btn btn-sm btn-coral" onclick="disconnectProvider()">Disconnect / Switch</button>
    </div>
  ` : `
    <div style="margin-bottom:10px;font-family:var(--font-mono);font-size:0.78rem;font-weight:700;">
      Choose <strong>ONE</strong> mail provider. Outbound messages are always queued as drafts requiring your explicit approval.
    </div>
  `;

  html += `<div class="provider-grid">
    ${MAIL_PROVIDERS.map(p => `
      <button type="button" class="provider-card ${sel === p.id ? 'selected' : ''}" onclick="selectMailProvider('${p.id}')">
        <div class="p-name">${esc(p.name)}</div>
        <div class="p-sub">${esc(p.sub)}</div>
      </button>
    `).join('')}
  </div>`;

  if (sel === 'thunderbird') {
    const accounts = tb.accounts || [];
    const bridge = tb.bridge || {};
    const bridgeOnline = !!bridge.online;
    const accountPicker = accounts.length ? `
      <div style="margin-bottom:12px;">
        <label class="field-label">Pick Your Signed-In Thunderbird Account</label>
        <select id="${prefix}-tb-account">
          ${accounts.map(a => `<option value="${esc(a.email)}" ${cfg.email === a.email ? 'selected' : ''}>${esc(a.email)} ${a.hostname ? `(${esc(a.hostname)})` : ''}</option>`).join('')}
        </select>
      </div>
    ` : `
      <div style="border:2px solid #111;background:#FFF4B8;padding:10px 12px;margin-bottom:12px;" class="mono">
        ${tb.installed ? 'Open Mozilla Thunderbird and sign in to your mail account once.' : `Install Thunderbird: <code>${esc(tb.install_hint || 'sudo dnf install thunderbird')}</code>`}
      </div>
    `;
    html += `
      <div style="border:2px solid #111;padding:16px;background:#FFFDF8;">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;">
          <strong>Mozilla Thunderbird Bridge</strong>
          <span class="tag ${bridgeOnline ? 'tag-lime' : 'tag-yellow'}">${bridgeOnline ? 'BRIDGE ONLINE' : 'ADD-ON OPTIONAL'}</span>
        </div>
        ${accountPicker}
        <div style="border:2px solid #111;background:${bridgeOnline ? '#ECFFB3' : '#F4EFE6'};padding:12px;margin-bottom:12px;" class="mono">
          ${bridgeOnline ? `Companion Add-on v${esc(bridge.version || '1.5.0')} synced (${esc(bridge.last_seen_seconds ?? 0)}s ago).` : `
            1. <a class="btn btn-sm btn-lime" href="/api/thunderbird/addon.xpi" download="employmaxing-bridge.xpi">Download employmaxing-bridge.xpi</a><br/>
            <div style="margin-top:6px;">2. Thunderbird &rarr; &#9776; Menu &rarr; Add-ons and Themes &rarr; &#9881; Gear &rarr; Install Add-on From File... &rarr; click <strong>EMPLOY &rarr; Test &amp; Sync Now</strong>.</div>
          `}
        </div>
        <div class="btn-row">
          <button type="button" class="btn btn-lime" onclick="connectThunderbird('${prefix}')">Connect Thunderbird</button>
          <button type="button" class="btn" onclick="refreshAll()">Re-Scan</button>
        </div>
      </div>
    `;
  } else if (['google', 'microsoft', 'yahoo'].includes(sel)) {
    const uri = redir[sel] || `${location.origin}/api/oauth/${sel}/callback`;
    const isReady = !!readyMap[sel];
    html += `
      <div style="border:2px solid #111;padding:16px;background:#FFFDF8;">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;">
          <strong>Sign in with ${esc(sel.toUpperCase())}</strong>
          <span class="tag ${isReady ? 'tag-lime' : 'tag-yellow'}">${isReady ? 'READY' : 'CLIENT ID NEEDED'}</span>
        </div>
        <button type="button" class="oauth-btn ${sel}" onclick="startOAuth('${sel}', '${prefix}')">Continue with ${esc(sel.toUpperCase())}</button>
        <details class="brutal-details" id="${prefix}-${sel}-setup">
          <summary>Configure Local ${esc(sel.toUpperCase())} OAuth Client ID (Redirect: ${esc(uri)})</summary>
          <div class="form-grid" style="margin-top:10px;">
            <div><label class="field-label">Client ID</label><input type="text" id="${prefix}-${sel}-cid" value="${esc(cfg.provider === sel ? (cfg.client_id || '') : '')}" /></div>
            <div><label class="field-label">Client Secret (Optional for PKCE)</label><input type="password" id="${prefix}-${sel}-csec" /></div>
          </div>
          <button type="button" class="btn btn-sm btn-lime" onclick="startOAuth('${sel}', '${prefix}')">Save &amp; Sign In &rarr;</button>
        </details>
      </div>
    `;
  } else if (sel === 'proton') {
    html += `
      <div style="border:2px solid #111;padding:16px;background:#FFFDF8;">
        <div class="form-grid">
          <div><label class="field-label">Proton Email</label><input type="email" id="${prefix}-proton-email" /></div>
          <div><label class="field-label">Proton Bridge Password</label><input type="password" id="${prefix}-proton-pass" /></div>
        </div>
        <button type="button" class="btn btn-black" onclick="saveDirectProvider('proton', '${prefix}')">Connect Proton Bridge</button>
      </div>
    `;
  } else {
    html += `
      <div style="border:2px solid #111;padding:16px;background:#FFFDF8;">
        <div class="form-grid">
          <div>
            <label class="field-label">API Preset</label>
            <select id="${prefix}-api-preset" onchange="applyCustomApiPreset('${prefix}', this.value)">
              <option value="custom">Custom HTTP REST API</option>
              <option value="resend">Resend</option>
              <option value="postmark">Postmark</option>
            </select>
          </div>
          <div><label class="field-label">Sender Email</label><input type="email" id="${prefix}-api-from" /></div>
          <div><label class="field-label">Send Endpoint URL (HTTPS)</label><input type="url" id="${prefix}-api-send-url" /></div>
          <div><label class="field-label">Inbox Endpoint URL (Optional HTTPS)</label><input type="url" id="${prefix}-api-inbox-url" /></div>
          <div><label class="field-label">API Key</label><input type="password" id="${prefix}-api-key" /></div>
          <div><label class="field-label">Auth Header</label><input type="text" id="${prefix}-api-header" value="Authorization" /></div>
        </div>
        <button type="button" class="btn btn-black" onclick="saveDirectProvider('custom_api', '${prefix}')">Connect Custom Mail API</button>
      </div>
    `;
  }
  return html;
}

function applyCustomApiPreset(prefix, preset) {
  const sendEl = document.getElementById(`${prefix}-api-send-url`);
  const hdrEl = document.getElementById(`${prefix}-api-header`);
  if (preset === 'resend') { sendEl.value = 'https://api.resend.com/emails'; hdrEl.value = 'Authorization'; }
  else if (preset === 'postmark') { sendEl.value = 'https://api.postmarkapp.com/email'; hdrEl.value = 'X-Postmark-Server-Token'; }
}

function renderSingleProviderWidgets() {
  const wizMount = document.getElementById('wiz-mail-mount');
  const mbMount = document.getElementById('mailbox-provider-mount');
  if (wizMount) wizMount.innerHTML = renderSingleProviderHTML('wiz');
  if (mbMount) mbMount.innerHTML = renderSingleProviderHTML('mb');
}

async function startOAuth(provider, prefix) {
  const cidEl = document.getElementById(`${prefix}-${provider}-cid`);
  const csecEl = document.getElementById(`${prefix}-${provider}-csec`);
  const hasReady = !!((STATE.mailCfg && STATE.mailCfg.oauth_ready && STATE.mailCfg.oauth_ready[provider]) || (cidEl && cidEl.value.trim()));
  let popup = hasReady ? window.open('about:blank', `employmaxing_oauth_${provider}`, 'width=540,height=680') : null;
  try {
    const res = await api(`/api/oauth/${provider}/start`, {
      method: 'POST',
      body: JSON.stringify({ client_id: cidEl ? cidEl.value.trim() : '', client_secret: csecEl ? csecEl.value.trim() : '' }),
    });
    if (popup && !popup.closed) popup.location.href = res.auth_url;
    else window.location.href = res.auth_url;
  } catch (e) {
    if (popup && !popup.closed) popup.close();
    if (String(e.message).includes('OAUTH_NOT_REGISTERED')) {
      const det = document.getElementById(`${prefix}-${provider}-setup`);
      if (det) {
        det.open = true;
        if (!det.querySelector('.oauth-hint-box')) {
          const hint = document.createElement('div');
          hint.className = 'inline-result warn oauth-hint-box';
          hint.innerHTML = `<strong>Direct ${provider.toUpperCase()} OAuth needs a 1-time Client ID</strong> (local-first apps have no cloud middleman). <button type="button" class="btn btn-sm btn-lime" onclick="selectMailProvider('thunderbird')">Use Thunderbird ★ Instead</button>`;
          det.prepend(hint);
        }
      }
    } else toast(e.message);
  }
}

async function saveDirectProvider(provider, prefix) {
  try {
    let payload = { provider };
    if (provider === 'proton') {
      payload = { provider: 'proton', auth_mode: 'proton_bridge', email: document.getElementById(`${prefix}-proton-email`).value.trim(), password: document.getElementById(`${prefix}-proton-pass`).value };
    } else if (provider === 'custom_api') {
      const preset = document.getElementById(`${prefix}-api-preset`).value;
      payload = {
        provider: 'custom_api', auth_mode: 'api_key', api_preset: preset,
        from_email: document.getElementById(`${prefix}-api-from`).value.trim(),
        email: document.getElementById(`${prefix}-api-from`).value.trim(),
        send_url: document.getElementById(`${prefix}-api-send-url`).value.trim(),
        inbox_url: document.getElementById(`${prefix}-api-inbox-url`).value.trim(),
        api_key: document.getElementById(`${prefix}-api-key`).value.trim(),
        auth_header: document.getElementById(`${prefix}-api-header`).value.trim() || 'Authorization',
        auth_prefix: preset === 'postmark' ? '' : 'Bearer ',
      };
    }
    await api('/api/mail-config', { method: 'POST', body: JSON.stringify(payload) });
    toast(`Connected ${provider.toUpperCase()}!`);
    refreshAll();
  } catch (e) { toast(`Mail setup error: ${e.message}`); }
}

async function connectThunderbird(prefix) {
  try {
    const accEl = document.getElementById(`${prefix}-tb-account`);
    const res = await api('/api/thunderbird/connect', { method: 'POST', body: JSON.stringify({ email: accEl ? accEl.value : '' }) });
    toast(`Connected Thunderbird (${res.email || 'local profile'})!`);
    refreshAll();
  } catch (e) { toast(e.message); }
}

async function disconnectProvider() {
  try {
    await api('/api/mail-config/disconnect', { method: 'POST', body: '{}' });
    toast('Disconnected mail provider.');
    refreshAll();
  } catch (e) { toast(e.message); }
}

/* ==================== CORE SYNC & DECISION CENTRE ==================== */

async function refreshAll() {
  try {
    const [onb, dash, analytics, integrations, empRes, discStatus, factsRes, jobsRes, emailsRes, formsRes, mailCfg, profRes] = await Promise.all([
      api('/api/onboarding/status'),
      api('/api/dashboard'),
      api('/api/analytics'),
      api('/api/integrations'),
      api('/api/employers'),
      api('/api/discovery/status'),
      api('/api/facts'),
      api('/api/jobs'),
      api('/api/emails'),
      api('/api/forms'),
      api('/api/mail-config'),
      api('/api/profile'),
    ]);

    STATE.onboarding = onb;
    STATE.dashboard = dash;
    STATE.analytics = analytics;
    STATE.integrations = integrations;
    STATE.employers = empRes.employers || [];
    STATE.sources = discStatus.sources || [];
    STATE.sourceRuns = discStatus.recent_runs || [];
    STATE.discoveryControl = discStatus.control || { paused: false };
    STATE.worker = discStatus.worker || dash.worker || {};
    STATE.facts = factsRes.facts || [];
    STATE.portfolio = profRes.portfolio || [];
    STATE.jobs = jobsRes.jobs || [];
    STATE.emails = emailsRes.emails || [];
    STATE.forms = formsRes.forms || [];
    STATE.mailCfg = mailCfg;
    if (mailCfg.configured && mailCfg.provider) STATE.selectedProvider = mailCfg.provider;
    STATE.browserCdpAvailable = !!formsRes.browser_cdp_available;
    STATE.detectedBrowser = formsRes.detected_browser || '';

    const obBadge = document.getElementById('badge-onboarding');
    if (obBadge) {
      obBadge.textContent = onb.completed ? 'DONE' : 'SETUP';
      obBadge.className = `nav-badge ${onb.completed ? '' : 'alert'}`;
    }

    populateWizardStep2(onb.defaults, STATE.facts);
    populateJobDropdowns();
    populateEmployerDropdown();
    renderNextStepBar();
    renderDashboard(dash);
    renderAnalytics(analytics, integrations);
    renderSources();
    renderFacts();
    renderMasterProfile(profRes);
    renderJobs();
    renderMailConfig(mailCfg);
    renderSingleProviderWidgets();
    renderEmails();
    renderForms();

    if (!STATE.initialRouted) {
      STATE.initialRouted = true;
      const params = new URLSearchParams(location.search);
      if (params.get('oauth') === 'ok') {
        switchView('mailbox');
      } else if (!onb.completed && STATE.facts.length === 0 && STATE.jobs.length === 0 && STATE.sources.length === 0) {
        switchView('onboarding');
      }
    }
  } catch (err) {
    toast(`Sync error: ${err.message}`);
  }
}

function renderNextStepBar() {
  const bar = document.getElementById('next-step-bar');
  if (!bar) return;
  const onb = STATE.onboarding || {};
  const pendingFacts = (STATE.facts || []).filter(f => f.consent_status === 'pending_review').length;
  const sources = STATE.sources || [];
  const jobs = STATE.jobs || [];
  const strong = jobs.filter(j => ['A', 'B'].includes(j.fit_tier));

  let label = 'YOUR NEXT STEP';
  let text = '';
  let btnLabel = '';
  let btnAction = '';

  if (!onb.has_resume && STATE.facts.length === 0) {
    label = 'STEP 1 // IMPORT RESUME';
    text = 'Upload your resume so Employmaxing can extract facts with provenance (nothing is used until you approve it).';
    btnLabel = 'Upload Resume →';
    btnAction = "switchView('onboarding');goWizardStep(1);";
  } else if (pendingFacts > 0) {
    label = 'STEP 2 // REVIEW CONSENT LEDGER';
    text = `${pendingFacts} candidate fact(s) are pending review before they can be used in matching, resumes, or forms.`;
    btnLabel = `Review ${pendingFacts} Fact(s) →`;
    btnAction = "jumpToFacts('pending_review');";
  } else if (sources.length === 0) {
    label = 'STEP 3 // CONFIGURE TARGET EMPLOYERS';
    text = 'Add your target employers (Greenhouse, Lever, Ashby, or JSON-LD career pages) to discover jobs automatically.';
    btnLabel = 'Add Target Employers →';
    btnAction = "switchView('sources');";
  } else if (jobs.length === 0) {
    label = 'STEP 4 // RUN DISCOVERY SCAN';
    text = `${sources.length} employer source(s) configured. Run a discovery scan to ingest & rank open roles!`;
    btnLabel = 'Scan Employer Boards →';
    btnAction = 'triggerDiscoveryRun();';
  } else {
    label = 'DECISION CENTRE READY';
    text = `${jobs.length} canonical job(s) (${strong.length} Tier A/B matches) across ${sources.length} monitored employer source(s).`;
    btnLabel = 'Review Ranked Jobs →';
    btnAction = "switchView('jobs');";
  }

  bar.innerHTML = `
    <div>
      <div class="ns-label">${label}</div>
      <div class="ns-text">${text}</div>
    </div>
    <button type="button" class="btn btn-sm btn-lime" onclick="${btnAction}">${btnLabel}</button>
  `;
}

function renderDashboard(dash) {
  const c = dash.counts || {};
  const w = STATE.worker || {};

  document.getElementById('footer-datadir').textContent = `DATA: ${dash.data_dir}`;
  document.getElementById('footer-worker').textContent = `WORKER: ${(w.state || 'stopped').toUpperCase()}`;

  document.getElementById('kpi-approved-facts').textContent = c.facts_approved ?? 0;
  document.getElementById('kpi-pending-facts').textContent = c.facts_pending_consent ?? 0;
  document.getElementById('kpi-sources').textContent = c.sources_total ?? 0;
  document.getElementById('kpi-strong-matches').textContent = c.jobs_strong_matches ?? 0;
  document.getElementById('kpi-verified-active').textContent = c.jobs_verified_active ?? 0;
  document.getElementById('kpi-applied-jobs').textContent = c.jobs_applied ?? 0;
  document.getElementById('kpi-interviews').textContent = c.jobs_interviews ?? 0;
  document.getElementById('kpi-replies').textContent = c.inbox_replies ?? 0;

  document.getElementById('badge-pending-facts').textContent = c.facts_pending_consent ?? 0;
  document.getElementById('badge-sources').textContent = c.sources_total ?? 0;
  document.getElementById('badge-jobs').textContent = c.jobs_total ?? 0;
  document.getElementById('badge-mail').textContent = (c.emails_pending_approval ?? 0) + (c.inbox_replies ?? 0);
  document.getElementById('badge-forms').textContent = c.forms_pending ?? 0;

  // Honest Worker Status Banner
  const wb = document.getElementById('worker-status-banner');
  if (wb) {
    const cls = w.online ? (w.paused ? 'warn' : 'ok') : 'warn';
    wb.innerHTML = `
      <div class="banner ${cls}">
        <span><strong>DISCOVERY WORKER: ${(w.state || 'stopped').toUpperCase()}</strong> — ${esc(w.note || '')} (Queue depth: ${w.queue_depth ?? 0})</span>
        <button class="btn btn-sm btn-black" onclick="triggerDiscoveryRun()">Run Scan Now</button>
      </div>
    `;
  }

  const alerts = [];
  if (c.sources_failing > 0) {
    alerts.push(`<div class="banner danger"><span>SOURCE ATTENTION: ${c.sources_failing} job source(s) reported an error on their last check.</span><button class="btn btn-sm btn-black" onclick="switchView('sources')">Inspect Sources</button></div>`);
  }
  if (c.facts_pending_consent > 0) {
    alerts.push(`<div class="banner warn"><span>CONSENT GATE: ${c.facts_pending_consent} fact(s) await your approval before use.</span><button class="btn btn-sm btn-black" onclick="switchView('consent')">Review Facts</button></div>`);
  }
  if (c.interview_invites > 0) {
    alerts.push(`<div class="banner ok"><span>RECRUITER SIGNAL: ${c.interview_invites} interview/screen message(s) in your inbox!</span><button class="btn btn-sm btn-black" onclick="switchView('mailbox')">Open Mailbox</button></div>`);
  }
  document.getElementById('dashboard-alerts').innerHTML = alerts.join('');

  const events = dash.recent_events || [];
  const tbody = document.getElementById('events-tbody');
  tbody.innerHTML = events.length ? events.map(e => `
    <tr>
      <td class="mono">${esc(e.created_at)}</td>
      <td><span class="tag tag-yellow">${esc(e.event_type)}</span></td>
      <td>${esc(e.summary)}</td>
    </tr>
  `).join('') : '<tr><td colspan="3"><div class="empty-state">No audit events recorded yet.</div></td></tr>';
}

function renderAnalytics(an, integ) {
  const fMount = document.getElementById('analytics-funnel-mount');
  if (fMount && an && an.funnel) {
    const f = an.funnel;
    const rows = [
      ['Discovered (Unique)', f.discovered],
      ['Employer-Verified Active', f.verified_active],
      ['Hard-Constraint Eligible', f.eligible],
      ['Shortlisted by Candidate', f.shortlisted],
      ['Materials Prepared', f.prepared],
      ['Confirmed Submitted', f.submitted],
      ['Recruiter Response', f.recruiter_response],
      ['Qualified Interview', f.interview],
      ['Offer', f.offer],
    ];
    fMount.innerHTML = `
      <div class="mono" style="display:grid;grid-template-columns:1fr auto;gap:6px;">
        ${rows.map(([lbl, val]) => `<div style="padding:4px 6px;border-bottom:1px solid #ddd;">${esc(lbl)}</div><div style="padding:4px 8px;font-weight:900;">${val}</div>`).join('')}
      </div>
      ${an.effort && an.effort.qualified_interviews_per_hour !== null ? `<div class="mono" style="margin-top:8px;"><strong>Interviews / Hour Logged:</strong> ${an.effort.qualified_interviews_per_hour} (${an.effort.total_hours_logged}h logged)</div>` : ''}
      ${an.sample_size_warning ? `<div class="mono" style="margin-top:8px;font-size:0.73rem;color:#555;">${esc(an.sample_size_warning)}</div>` : ''}
    `;
  }

  const iMount = document.getElementById('integrations-disclosure-mount');
  if (iMount && integ && integ.network_disclosures) {
    iMount.innerHTML = integ.network_disclosures.map(d => `
      <div style="border:2px solid #111;padding:8px 10px;margin-bottom:8px;background:#FFFDF8;">
        <div style="display:flex;justify-content:space-between;align-items:center;">
          <strong>${esc(d.integration)}</strong>
          <span class="tag ${d.active ? 'tag-lime' : ''}">${d.active ? 'ACTIVE' : 'INACTIVE'}</span>
        </div>
        <div class="mono" style="font-size:0.74rem;margin-top:4px;color:#444;">${esc(d.data_sent)}</div>
      </div>
    `).join('');
  }
}

/* ==================== EMPLOYERS & JOB SOURCES ==================== */

function populateEmployerDropdown() {
  const sel = document.getElementById('src-employer-id');
  if (!sel) return;
  const prev = sel.value;
  sel.innerHTML = `<option value="">— Select employer (${STATE.employers.length}) —</option>` + STATE.employers.map(e =>
    `<option value="${esc(e.id)}">${esc(e.name)} (${esc(e.priority)})</option>`
  ).join('');
  if (prev && STATE.employers.some(e => e.id === prev)) sel.value = prev;
  else if (STATE.employers.length === 1) sel.value = STATE.employers[0].id;
}

async function addEmployerAndDetect() {
  const name = document.getElementById('emp-name').value.trim();
  const careers_url = document.getElementById('emp-careers-url').value.trim();
  const canonical_domain = document.getElementById('emp-domain').value.trim();
  const priority = document.getElementById('emp-priority').value;
  if (!name) return toast('Enter an Employer Name first.');

  setInlineResult('source-action-result', 'warn', `Saving employer <strong>${esc(name)}</strong> and probing job board...`);
  try {
    const emp = await api('/api/employers', { method: 'POST', body: JSON.stringify({ name, careers_url, canonical_domain, priority }) });
    document.getElementById('emp-name').value = '';
    document.getElementById('emp-careers-url').value = '';
    document.getElementById('emp-domain').value = '';

    if (careers_url) {
      const disc = await api(`/api/employers/${encodeURIComponent(emp.id)}/discover-source`, { method: 'POST', body: JSON.stringify({ careers_url }) });
      if (disc.source_type && disc.source_key) {
        const src = await api('/api/sources', {
          method: 'POST',
          body: JSON.stringify({
            employer_id: emp.id,
            source_type: disc.source_type,
            source_key: disc.source_key,
            region_or_instance: disc.region_or_instance || 'global',
            base_url: disc.base_url || careers_url,
            discovery_state: disc.discovery_state,
          }),
        });
        setInlineResult('source-action-result', 'ok', `${esc(disc.message)} Saved source <code>${esc(src.id)}</code>! Click <strong>Scan Now</strong> in the table below to ingest jobs.`);
      } else {
        setInlineResult('source-action-result', 'warn', `Saved employer <strong>${esc(emp.name)}</strong>. Auto-detect status: <code>${esc(disc.discovery_state)}</code> — ${esc(disc.message)}`);
      }
    } else {
      setInlineResult('source-action-result', 'ok', `Saved employer <strong>${esc(emp.name)}</strong>. Configure its board slug on the right.`);
    }
    refreshAll();
  } catch (e) {
    setInlineResult('source-action-result', 'err', `Error: ${esc(e.message)}`);
  }
}

async function addSourceDirect() {
  const employer_id = document.getElementById('src-employer-id').value;
  const source_type = document.getElementById('src-type').value;
  const source_key = document.getElementById('src-key').value.trim();
  const region_or_instance = document.getElementById('src-region').value;
  const base_url = document.getElementById('src-base-url').value.trim();
  if (!employer_id || !source_key) return toast('Select an Employer and enter the Board Token / Slug.');

  setInlineResult('source-action-result', 'warn', `Configuring & testing ${esc(source_type.toUpperCase())} source '${esc(source_key)}'...`);
  try {
    const src = await api('/api/sources', { method: 'POST', body: JSON.stringify({ employer_id, source_type, source_key, region_or_instance, base_url }) });
    const testRes = await api(`/api/sources/${encodeURIComponent(src.id)}/test`, { method: 'POST', body: '{}' });
    if (testRes.ok) {
      setInlineResult('source-action-result', 'ok', `Source <code>${esc(src.id)}</code> verified (state: <strong>${esc(testRes.discovery_state)}</strong>, ${testRes.records_returned} published posting(s)). Click <strong>Scan Now</strong> to ingest!`);
    } else {
      setInlineResult('source-action-result', 'err', `Source saved, but test failed (${esc(testRes.error_code)}): ${esc(testRes.error)}`);
    }
    document.getElementById('src-key').value = '';
    refreshAll();
  } catch (e) {
    setInlineResult('source-action-result', 'err', `Error: ${esc(e.message)}`);
  }
}

async function testSourceNow(id) {
  setInlineResult('source-action-result', 'warn', `Testing connection for <code>${esc(id)}</code>...`);
  try {
    const res = await api(`/api/sources/${encodeURIComponent(id)}/test`, { method: 'POST', body: '{}' });
    if (res.ok) {
      setInlineResult('source-action-result', 'ok', `<strong>Test OK (${esc(res.discovery_state)}):</strong> ${res.records_returned} published job(s) returned.`);
    } else {
      setInlineResult('source-action-result', 'err', `<strong>Test Failed (${esc(res.error_code)}):</strong> ${esc(res.error)}`);
    }
    refreshAll();
  } catch (e) { setInlineResult('source-action-result', 'err', esc(e.message)); }
}

async function scanSingleSourceNow(id) {
  setInlineResult('source-action-result', 'warn', `Scanning source <code>${esc(id)}</code>, deduplicating, and scoring matches...`);
  try {
    const res = await api(`/api/sources/${encodeURIComponent(id)}/run`, { method: 'POST', body: '{}' });
    if (res.ok) {
      const r = res.run;
      setInlineResult('source-action-result', 'ok', `<strong>Scan Complete:</strong> ${r.records_seen} seen · ${r.jobs_created} new · ${r.jobs_updated} updated · ${r.duplicates_found} possible duplicate(s) (${r.duration_ms} ms).`);
    } else {
      setInlineResult('source-action-result', 'err', `<strong>Scan Error (${esc(res.error_code)}):</strong> ${esc(res.error)}`);
    }
    refreshAll();
  } catch (e) { setInlineResult('source-action-result', 'err', esc(e.message)); }
}

async function triggerDiscoveryRun() {
  try {
    const res = await api('/api/discovery/run', { method: 'POST', body: JSON.stringify({ background_drain: true }) });
    toast(`Queued Discovery Task ${res.task_id}! Syncing results shortly...`);
    setInlineResult('source-action-result', 'ok', `Enqueued Discovery Task <code>${esc(res.task_id)}</code>. Refreshing...`);
    setTimeout(refreshAll, 1800);
  } catch (e) { toast(e.message); }
}

async function toggleDiscoveryPause() {
  const paused = !!(STATE.discoveryControl && STATE.discoveryControl.paused);
  try {
    await api(paused ? '/api/discovery/resume' : '/api/discovery/pause', { method: 'POST', body: '{}' });
    toast(paused ? 'Resumed scheduled discovery.' : 'Paused scheduled discovery.');
    refreshAll();
  } catch (e) { toast(e.message); }
}

function renderSources() {
  const pauseBtn = document.getElementById('btn-pause-resume');
  if (pauseBtn && STATE.discoveryControl) {
    pauseBtn.textContent = STATE.discoveryControl.paused ? 'Resume Scheduled Scans' : 'Pause Scheduled Scans';
  }

  const tbody = document.getElementById('sources-tbody');
  if (tbody) {
    tbody.innerHTML = STATE.sources.length ? STATE.sources.map(s => {
      const stCls = s.discovery_state === 'test_succeeded' ? 'tag-lime' : (s.last_error_code ? 'tag-coral' : 'tag-yellow');
      return `
        <tr>
          <td>
            <strong>${esc(s.employer_name || s.employer_id)}</strong>
            <div class="mono" style="font-size:0.75rem;">${esc(s.source_type.toUpperCase())} :: <code>${esc(s.source_key)}</code> (${esc(s.region_or_instance)})</div>
          </td>
          <td><span class="tag ${stCls}">${esc(s.discovery_state)}</span></td>
          <td class="mono">Every ${s.poll_interval_minutes}m</td>
          <td class="mono" style="font-size:0.75rem;">
            <div>OK: ${esc(s.last_success_at || 'never')}</div>
            ${s.last_error_code ? `<div style="color:#B00020;font-weight:800;">ERR (${esc(s.last_error_code)}): ${esc(s.last_error_summary)}</div>` : ''}
          </td>
          <td>
            <div class="btn-row">
              <button class="btn btn-sm btn-yellow" onclick="testSourceNow('${esc(s.id)}')">Test</button>
              <button class="btn btn-sm btn-lime" onclick="scanSingleSourceNow('${esc(s.id)}')">Scan Now</button>
            </div>
          </td>
        </tr>
      `;
    }).join('') : '<tr><td colspan="5"><div class="empty-state">No employer job sources configured yet. Add an employer above!</div></td></tr>';
  }

  const rbody = document.getElementById('source-runs-tbody');
  if (rbody) {
    rbody.innerHTML = STATE.sourceRuns.length ? STATE.sourceRuns.map(r => `
      <tr>
        <td class="mono">${esc(r.started_at)}</td>
        <td><strong>${esc(r.employer_name || r.source_key || r.source_id)}</strong> <span class="tag">${esc(r.source_type || '')}</span></td>
        <td><span class="tag ${r.status === 'succeeded' ? 'tag-lime' : 'tag-coral'}">${esc(r.status)}</span></td>
        <td class="mono">${r.records_seen} seen / ${r.jobs_created} new / ${r.jobs_updated} upd / ${r.duplicates_found} dup</td>
        <td class="mono" style="font-size:0.74rem;">${r.duration_ms}ms ${r.error_code ? `| ERR: ${esc(r.error_code)}` : ''}</td>
      </tr>
    `).join('') : '<tr><td colspan="5"><div class="empty-state">No source scans recorded yet.</div></td></tr>';
  }
}

/* ==================== FACTS, PORTFOLIO & PROFILE ==================== */

function jumpToFacts(status) {
  switchView('consent');
  const btn = document.querySelector(`#fact-filter-tabs .subtab[data-filter="${status}"]`);
  filterFacts(status, btn);
}

function filterFacts(status, btn) {
  STATE.factFilter = status;
  document.querySelectorAll('#fact-filter-tabs .subtab').forEach(b => b.classList.remove('active'));
  if (btn) btn.classList.add('active');
  renderFacts();
}

function renderFacts() {
  const rows = STATE.facts.filter(f => {
    if (STATE.factFilter === 'all') return true;
    if (STATE.factFilter === 'rejected') return ['rejected', 'redacted'].includes(f.consent_status);
    return f.consent_status === STATE.factFilter;
  });
  const tbody = document.getElementById('facts-tbody');
  if (!tbody) return;
  if (!rows.length) {
    tbody.innerHTML = '<tr><td colspan="6"><div class="empty-state">No facts in this filter.</div></td></tr>';
    return;
  }
  tbody.innerHTML = rows.map(f => {
    const tagCls = f.consent_status === 'approved' ? 'tag-lime' : (f.consent_status === 'pending_review' ? 'tag-yellow' : 'tag-coral');
    return `
      <tr>
        <td class="mono">#${f.id} <span class="tag">v${f.version_number || 1}</span></td>
        <td>
          <span class="tag tag-black">${esc(f.category)}</span>
          <div class="mono" style="margin-top:4px;font-weight:700;">${esc(f.fact_key)}</div>
        </td>
        <td><input type="text" id="fact-val-${f.id}" value="${esc(f.fact_value)}" /></td>
        <td class="mono" style="font-size:0.75rem;">
          <div><strong>SRC:</strong> ${esc(f.source)}</div>
          <div><strong>SCOPES:</strong> ${esc(f.approved_for_usage || f.planned_usage)}</div>
          ${f.source_url ? `<a href="${esc(safeUrl(f.source_url))}" target="_blank" rel="noopener noreferrer">source &nearr;</a>` : ''}
        </td>
        <td><span class="tag ${tagCls}">${esc(f.consent_status)}</span></td>
        <td>
          <div class="btn-row">
            <button class="btn btn-sm btn-lime" onclick="updateFact(${f.id}, 'approved')">Approve</button>
            <button class="btn btn-sm btn-coral" onclick="revokeFact(${f.id})">Revoke</button>
            <button class="btn btn-sm" onclick="showFactVersions(${f.id})">History</button>
          </div>
        </td>
      </tr>
    `;
  }).join('');
}

async function updateFact(id, consent_status) {
  const valInput = document.getElementById(`fact-val-${id}`);
  try {
    await api(`/api/facts/${id}`, {
      method: 'PATCH',
      body: JSON.stringify({ consent_status, fact_value: valInput ? valInput.value : undefined }),
    });
    toast(`Fact #${id} saved (${consent_status.toUpperCase()})`);
    refreshAll();
  } catch (e) { toast(e.message); }
}

async function revokeFact(id) {
  try {
    await api(`/api/facts/${id}/revoke`, { method: 'POST', body: JSON.stringify({ reason: 'Revoked in Consent Ledger' }) });
    toast(`Revoked Fact #${id} (any unsent drafts/forms using it were flagged for review).`);
    refreshAll();
  } catch (e) { toast(e.message); }
}

async function showFactVersions(id) {
  try {
    const res = await api(`/api/facts/${id}/versions`);
    const box = document.getElementById('fact-versions-box');
    box.innerHTML = `
      <div class="inline-result warn">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;">
          <strong>REVISION HISTORY FOR FACT #${id}</strong>
          <button class="btn btn-sm" onclick="document.getElementById('fact-versions-box').innerHTML=''">Close</button>
        </div>
        ${(res.versions || []).map(v => `<div>v${v.version_number} [${esc(v.consent_status)}] "${esc(v.fact_value)}" — src: ${esc(v.source)} (${esc(v.created_at)})</div>`).join('')}
      </div>
    `;
  } catch (e) { toast(e.message); }
}

async function approveAllFacts() {
  try {
    const res = await api('/api/facts/approve-all', { method: 'POST', body: '{}' });
    toast(`Approved ${res.approved_count} pending fact(s)!`);
    refreshAll();
  } catch (e) { toast(e.message); }
}

async function runEnrichment() {
  toast('Running profile discovery...');
  try {
    const payload = {
      github: document.getElementById('enrich-github').value.trim(),
      website: document.getElementById('enrich-website').value.trim(),
    };
    const rInput = document.getElementById('enrich-resume-file');
    if (rInput && rInput.files && rInput.files[0]) {
      payload.resume_filename = rInput.files[0].name;
      payload.resume_b64 = await fileToBase64(rInput.files[0]);
    }
    const lInput = document.getElementById('enrich-linkedin-file');
    if (lInput && lInput.files && lInput.files[0]) {
      payload.linkedin_filename = lInput.files[0].name;
      payload.linkedin_b64 = await fileToBase64(lInput.files[0]);
    }
    const res = await api('/api/enrich', { method: 'POST', body: JSON.stringify(payload) });
    toast(`Discovery complete: ${res.pending_review_count} fact(s) awaiting consent.`);
    refreshAll();
  } catch (e) { toast(e.message); }
}

async function addCustomFact() {
  try {
    await api('/api/facts', {
      method: 'POST',
      body: JSON.stringify({
        category: document.getElementById('new-fact-cat').value,
        fact_key: document.getElementById('new-fact-key').value.trim(),
        fact_value: document.getElementById('new-fact-val').value.trim(),
        planned_usage: document.getElementById('new-fact-usage').value.trim(),
        consent_status: 'approved',
      }),
    });
    document.getElementById('new-fact-key').value = '';
    document.getElementById('new-fact-val').value = '';
    toast('Saved approved fact!');
    refreshAll();
  } catch (e) { toast(e.message); }
}

async function addPortfolioItem() {
  const title = document.getElementById('pf-title').value.trim();
  if (!title) return toast('Enter a Project / Sample Title.');
  try {
    await api('/api/portfolio', {
      method: 'POST',
      body: JSON.stringify({
        title,
        url_or_path: document.getElementById('pf-url').value.trim(),
        role_performed: document.getElementById('pf-role').value.trim(),
        tools_csv: document.getElementById('pf-tools').value.trim(),
        job_families_csv: document.getElementById('pf-families').value.trim(),
        share_permission: document.getElementById('pf-perm').value,
        results: document.getElementById('pf-results').value.trim(),
      }),
    });
    ['pf-title', 'pf-url', 'pf-role', 'pf-tools', 'pf-families', 'pf-results'].forEach(id => { document.getElementById(id).value = ''; });
    toast('Portfolio item saved!');
    refreshAll();
  } catch (e) { toast(e.message); }
}

function renderMasterProfile(prof) {
  document.getElementById('profile-approved-badge').textContent = `${prof.approved_count || 0} APPROVED (${prof.profile_version_id || 'profile-0'})`;
  const byCat = prof.approved_by_category || {};
  const keys = Object.keys(byCat);
  const body = document.getElementById('master-profile-body');
  body.innerHTML = keys.length ? keys.map(cat => `
    <div style="margin-bottom:12px;">
      <div style="margin-bottom:4px;"><span class="tag tag-black">${esc(cat)}</span></div>
      ${byCat[cat].map(f => `<div class="mono" style="padding:5px 8px;border:2px solid #111;margin-bottom:4px;background:#FFFDF8;"><strong>${esc(f.fact_key)} (v${f.version_number || 1}):</strong> ${esc(f.fact_value)}</div>`).join('')}
    </div>
  `).join('') : '<div class="empty-state">No approved profile facts yet.</div>';

  const pfMount = document.getElementById('portfolio-list-mount');
  if (pfMount) {
    const items = STATE.portfolio || [];
    pfMount.innerHTML = items.length ? items.map(it => `
      <div class="mono" style="border:2px solid #111;padding:8px;margin-bottom:6px;background:#FFFDF8;">
        <strong>#${it.id} ${esc(it.title)}</strong> <span class="tag ${it.share_permission === 'approved' ? 'tag-lime' : 'tag-yellow'}">${esc(it.share_permission)}</span>
        <div>Tools: ${esc(it.tools_csv)} | Families: ${esc(it.job_families_csv)}</div>
        ${it.url_or_path ? `<a href="${esc(safeUrl(it.url_or_path))}" target="_blank" rel="noopener noreferrer">${esc(it.url_or_path)} &nearr;</a>` : ''}
      </div>
    `).join('') : '<div class="mono" style="color:#555;">No portfolio samples added yet.</div>';
  }
}

async function runLinkedInAudit() {
  try {
    const payload = { linkedin_text: document.getElementById('li-audit-text').value.trim() };
    const fInput = document.getElementById('li-audit-file');
    if (fInput && fInput.files && fInput.files[0]) {
      payload.linkedin_filename = fInput.files[0].name;
      payload.linkedin_b64 = await fileToBase64(fInput.files[0]);
    }
    const res = await api('/api/linkedin-audit', { method: 'POST', body: JSON.stringify(payload) });
    document.getElementById('li-audit-output').innerHTML = `<pre class="code-block">${esc(res.markdown)}</pre>`;
    toast('Consistency check complete!');
  } catch (e) { toast(e.message); }
}

/* ==================== RANKED JOBS, EVIDENCE MATCHING & APPLICATIONS ==================== */

const APP_STAGES = [
  'Discovered', 'Needs Review', 'Shortlisted', 'Preparing', 'Ready for Submission',
  'Submitted', 'Recruiter Contact', 'Phone Screen', 'Technical', 'Assessment',
  'Onsite / Final', 'Interviewing', 'Offer', 'Accepted', 'Rejected', 'Withdrawn', 'Closed',
];
const QUEUE_STAGES = new Set(['Discovered', 'Needs Review', 'Shortlisted', 'Saved', 'Preparing', 'Tailored', 'Ready for Submission']);
const INTERVIEW_STAGES = new Set(['Phone Screen', 'Technical', 'Assessment', 'Onsite / Final', 'Interviewing', 'Offer', 'Accepted']);

function jumpToJobs(flt) {
  switchView('jobs');
  const btn = document.querySelector(`#job-filter-tabs .subtab[data-jfilter="${flt}"]`);
  filterJobs(flt, btn);
}

function filterJobs(flt, btn) {
  STATE.jobFilter = flt;
  document.querySelectorAll('#job-filter-tabs .subtab').forEach(b => b.classList.remove('active'));
  if (btn) btn.classList.add('active');
  renderJobs();
}

async function rematchAllJobs() {
  toast('Recomputing eligibility & fit assessments from current approved profile...');
  for (const j of STATE.jobs) {
    await api(`/api/jobs/${encodeURIComponent(j.id)}/match`, { method: 'POST', body: '{}' });
  }
  toast('All jobs re-scored!');
  refreshAll();
}

function renderJobs() {
  const allJobs = STATE.jobs || [];
  const strongJobs = allJobs.filter(j => ['A', 'B'].includes(j.fit_tier));
  const potentialJobs = allJobs.filter(j => QUEUE_STAGES.has(j.stage));
  const appliedJobs = allJobs.filter(j => !QUEUE_STAGES.has(j.stage));
  const interviewJobs = allJobs.filter(j => INTERVIEW_STAGES.has(j.stage));

  document.getElementById('cnt-jobs-all').textContent = allJobs.length;
  document.getElementById('cnt-jobs-strong').textContent = strongJobs.length;
  document.getElementById('cnt-jobs-potential').textContent = potentialJobs.length;
  document.getElementById('cnt-jobs-applied').textContent = appliedJobs.length;
  document.getElementById('cnt-jobs-interviews').textContent = interviewJobs.length;

  const visible = STATE.jobFilter === 'strong' ? strongJobs
    : STATE.jobFilter === 'potential' ? potentialJobs
    : STATE.jobFilter === 'applied' ? appliedJobs
    : STATE.jobFilter === 'interviews' ? interviewJobs
    : allJobs;

  const tbody = document.getElementById('jobs-tbody');
  if (!visible.length) {
    tbody.innerHTML = '<tr><td colspan="5"><div class="empty-state">No jobs in this view. Configure target employers in 04 // Employers &amp; Sources and click Scan!</div></td></tr>';
    return;
  }

  tbody.innerHTML = visible.map(j => {
    const tierCls = j.fit_tier === 'A' ? 'tag-lime' : (j.fit_tier === 'B' ? 'tag-blue' : (j.fit_tier === 'Exclude' ? 'tag-coral' : 'tag-yellow'));
    const eligCls = j.eligibility_status === 'eligible' ? 'tag-lime' : (j.eligibility_status === 'ineligible' ? 'tag-coral' : 'tag-yellow');
    const actCls = j.active_status === 'verified_active' ? 'tag-lime' : (j.active_status === 'closed_or_removed' ? 'tag-coral' : 'tag-yellow');
    const stageOpts = APP_STAGES.map(s => `<option value="${s}" ${j.stage === s ? 'selected' : ''}>${s}</option>`).join('');

    return `
      <tr>
        <td>
          <strong>${esc(j.role)}</strong> · ${esc(j.company)}
          <div class="mono" style="font-size:0.74rem;margin-top:3px;">
            ${esc(j.location || 'Location unspecified')} (${esc(j.workplace_type || 'unknown')})
            ${j.salary_band ? ` | ${esc(j.salary_band)}` : ''}
          </div>
          <div class="mono" style="font-size:0.72rem;color:#444;margin-top:3px;">
            Published: <strong>${esc((j.source_published_at || '').slice(0, 10) || 'unknown')}</strong> |
            First seen: ${esc((j.first_seen_at || j.created_at || '').slice(0, 16))}
            ${j.url ? ` | <a href="${esc(safeUrl(j.url))}" target="_blank" rel="noopener noreferrer">Posting &nearr;</a>` : ''}
          </div>
          ${j.possible_duplicate_of ? `<div style="margin-top:4px;"><span class="tag tag-yellow">POSSIBLE DUPLICATE OF ${esc(j.possible_duplicate_of)}</span></div>` : ''}
        </td>
        <td>
          <div><span class="tag ${tierCls}">TIER ${esc(j.fit_tier || 'Unscored')}</span> ${j.fit_score != null ? `<strong class="mono">${j.fit_score}/100</strong>` : ''}</div>
          <div style="margin-top:4px;"><span class="tag ${eligCls}">ELIG: ${esc(j.eligibility_status || 'unknown')}</span></div>
        </td>
        <td>
          <span class="tag ${actCls}">${esc(j.active_status || 'unknown')}</span>
          <div class="mono" style="font-size:0.72rem;margin-top:4px;">SRC: ${esc(j.source_type || j.ats_type || 'manual')}</div>
        </td>
        <td><select onchange="updateJobStage('${esc(j.id)}', this.value)">${stageOpts}</select></td>
        <td>
          <div class="btn-row">
            <button class="btn btn-sm btn-lime" onclick="inspectJob('${esc(j.id)}')">Evidence &amp; Prep</button>
            <button class="btn btn-sm btn-blue" onclick="planFormForJob('${esc(j.id)}')">Form Plan</button>
            <button class="btn btn-sm" onclick="verifyJobNow('${esc(j.id)}')">Verify</button>
            <button class="btn btn-sm btn-coral" onclick="excludeJobNow('${esc(j.id)}')">Exclude</button>
          </div>
        </td>
      </tr>
    `;
  }).join('');
}

async function verifyJobNow(id) {
  try {
    const res = await api(`/api/jobs/${encodeURIComponent(id)}/verify`, { method: 'POST', body: '{}' });
    toast(`Job ${id} status: ${res.active_status}`);
    refreshAll();
  } catch (e) { toast(e.message); }
}

async function excludeJobNow(id) {
  try {
    await api(`/api/jobs/${encodeURIComponent(id)}/exclude`, { method: 'POST', body: JSON.stringify({ reason: 'Excluded from dashboard queue' }) });
    toast(`Excluded ${id}`);
    refreshAll();
  } catch (e) { toast(e.message); }
}

async function updateJobStage(id, stage) {
  try {
    await api(`/api/jobs/${encodeURIComponent(id)}`, { method: 'PATCH', body: JSON.stringify({ stage }) });
    toast(`Application status -> ${stage}`);
    refreshAll();
  } catch (e) { toast(e.message); }
}

async function prepareWorkspaceNow(id) {
  toast('Preparing evidence-backed application workspace...');
  try {
    await api(`/api/jobs/${encodeURIComponent(id)}/prepare-application`, { method: 'POST', body: '{}' });
    toast('Application workspace prepared!');
    inspectJob(id);
    refreshAll();
  } catch (e) { toast(e.message); }
}

async function markSubmittedModal(id) {
  const ref = prompt('Enter confirmation ID or receipt note (leave blank if none):', 'Submitted via employer portal');
  if (ref === null) return;
  const mins = prompt('Optional: approximate minutes spent on this application (for interviews/hour analytics):', '15');
  try {
    await api(`/api/applications/${encodeURIComponent(id)}/mark-submitted`, {
      method: 'POST',
      body: JSON.stringify({ confirmation_ref: ref, effort_minutes: mins && !isNaN(parseInt(mins, 10)) ? parseInt(mins, 10) : null }),
    });
    toast(`Confirmed submission receipt for ${id}!`);
    inspectJob(id);
    refreshAll();
  } catch (e) { toast(e.message); }
}

async function inspectJob(id) {
  try {
    const res = await api(`/api/jobs/${encodeURIComponent(id)}/artifacts`);
    const card = document.getElementById('job-inspector-card');
    card.style.display = 'block';
    const j = res.job;
    const asmt = res.assessment;
    const app = res.application;
    document.getElementById('inspector-title').textContent = `${j.role} · ${j.company}`;

    const dlHtml = (res.downloads || []).map(d => `<a class="btn btn-sm btn-lime" href="${esc(d.url)}" target="_blank">Download ${esc(d.name)}</a>`).join('');
    document.getElementById('inspector-downloads').innerHTML = `
      <button class="btn btn-sm btn-lime" onclick="prepareWorkspaceNow('${esc(id)}')">Prepare Tailored Workspace</button>
      <button class="btn btn-sm btn-blue" onclick="exportJobDocs('${esc(id)}')">Compile PDF &amp; DOCX</button>
      <button class="btn btn-sm btn-yellow" onclick="markSubmittedModal('${esc(id)}')">Confirm Submitted Receipt</button>
      ${dlHtml}
    `;

    let html = '';
    if (asmt) {
      const dims = asmt.dimensions || {};
      html += `
        <div class="banner ${asmt.eligibility_status === 'ineligible' ? 'danger' : (asmt.fit_tier === 'A' ? 'ok' : 'warn')}">
          <span><strong>FIT: ${asmt.fit_score ?? 'N/A'}/100 (TIER ${esc(asmt.fit_tier)})</strong> · ELIGIBILITY: <strong>${esc(asmt.eligibility_status.toUpperCase())}</strong> · ACTIVITY: <strong>${esc(j.active_status)}</strong> · PRIORITY: <strong>${esc(asmt.priority_label)}</strong></span>
        </div>
        <div class="mono" style="margin-bottom:12px;"><strong>RECOMMENDED NEXT STEP:</strong> ${esc(asmt.recommended_action)}</div>
        <div class="grid-2" style="margin-bottom:14px;">
          <div style="border:2px solid #111;padding:10px;background:#FFFDF8;" class="mono">
            <strong>6-DIMENSION FIT BREAKDOWN (Profile ${esc(asmt.candidate_profile_version_id)}):</strong>
            <div>Responsibilities: ${dims.responsibilities ?? 0}/25 | Skills: ${dims.skills ?? 0}/25 | Projects: ${dims.projects ?? 0}/20</div>
            <div>Seniority: ${dims.seniority ?? 0}/10 | Domain: ${dims.domain ?? 0}/10 | Preferences: ${dims.preferences ?? 0}/10</div>
            <div style="margin-top:8px;"><strong>ELIGIBILITY CHECKS:</strong></div>
            ${(asmt.eligibility_checks || []).map(c => `<div>[${esc(c.status.toUpperCase())}] ${esc(c.name)}: ${esc(c.reason)}</div>`).join('')}
          </div>
          <div style="border:2px solid #111;padding:10px;background:#FFFDF8;" class="mono">
            <strong>REQUIREMENT EVIDENCE (${(asmt.evidence || []).length}):</strong>
            ${(asmt.evidence || []).slice(0, 6).map(ev => `<div style="margin-top:4px;">[${esc(ev.match_strength.toUpperCase())}] ${esc(ev.requirement_text.slice(0, 95))} — <em>${esc(ev.explanation)}</em></div>`).join('')}
          </div>
        </div>
      `;
    }

    if ((res.portfolio_matches || []).length) {
      html += `<div style="border:2px solid #111;background:#ECFFB3;padding:10px;margin-bottom:12px;" class="mono"><strong>MATCHED PORTFOLIO SAMPLES:</strong> ${res.portfolio_matches.map(p => `${esc(p.title)} (${esc(p.reason)})`).join(' · ')}</div>`;
    }

    if (res.resume_audit && res.resume_audit.categories) {
      const cats = res.resume_audit.categories;
      html += `
        <div style="border:2px solid #111;background:#FFFDF0;padding:10px;margin-bottom:12px;" class="mono">
          <strong>5-CATEGORY RESUME DIAGNOSTICS:</strong>
          ATS Readability: <strong>${cats.ats_readability.score}/100</strong> |
          Role Relevance: <strong>${cats.role_relevance.score}/100</strong> |
          Achievement Quality: <strong>${cats.achievement_quality.score}/100</strong> |
          Authenticity: <strong>${cats.authenticity_and_consistency.score}/100</strong> |
          Human Readability: <strong>${cats.human_readability.score}/100</strong>
          ${(res.resume_audit.priority_fixes || []).length ? `<div style="margin-top:6px;">${res.resume_audit.priority_fixes.slice(0, 4).map(f => `• ${esc(f)}`).join('<br/>')}</div>` : ''}
        </div>
      `;
    }

    const resText = (res.artifacts && res.artifacts['resume.md']) || '';
    html += `
      <div style="margin-bottom:14px;">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;">
          <span class="tag tag-black">JOB-SPECIFIC RESUME (resume.md)</span>
          <button class="btn btn-sm btn-lime" onclick="saveAndScoreJobResume('${esc(id)}')">Save &amp; Run Diagnostics</button>
        </div>
        <textarea id="live-resume-editor" style="min-height:200px;">${esc(resText)}</textarea>
      </div>
    `;

    if (app && (app.events || []).length) {
      html += `<div class="mono" style="margin-bottom:12px;"><strong>APPLICATION TIMELINE:</strong> ${(app.events || []).map(ev => `[${esc(ev.created_at)}] ${esc(ev.summary)}`).join(' | ')}</div>`;
    }

    const postText = (res.artifacts && res.artifacts['posting.md']) || j.description_plain || '';
    if (postText) {
      html += `<div><div style="margin-bottom:6px;"><span class="tag tag-black">ORIGINAL JOB DESCRIPTION</span></div><pre class="code-block">${esc(postText)}</pre></div>`;
    }

    document.getElementById('inspector-body').innerHTML = html;
    card.scrollIntoView({ behavior: 'smooth' });
  } catch (e) { toast(e.message); }
}

async function saveAndScoreJobResume(id) {
  const ed = document.getElementById('live-resume-editor');
  try {
    await api(`/api/jobs/${encodeURIComponent(id)}/resume`, { method: 'POST', body: JSON.stringify({ content: ed ? ed.value : undefined, autofix: true }) });
    toast('Saved & evaluated resume!');
    inspectJob(id);
  } catch (e) { toast(e.message); }
}

async function exportJobDocs(id) {
  try {
    const res = await api(`/api/jobs/${encodeURIComponent(id)}/export`, { method: 'POST', body: '{}' });
    toast(`Compiled ${(res.exported || []).length} file(s)!`);
    inspectJob(id);
  } catch (e) { toast(e.message); }
}

async function fetchJobUrl() {
  const rawUrl = document.getElementById('job-url').value.trim();
  if (!rawUrl) return toast('Paste a job posting URL first.');
  const url = safeUrl(rawUrl);
  document.getElementById('job-url').value = url;
  setInlineResult('job-fetch-result', 'warn', 'Fetching job posting safely...');
  try {
    const res = await api('/api/jobs/fetch-url', { method: 'POST', body: JSON.stringify({ url }) });
    if (res.company) document.getElementById('job-company').value = res.company;
    if (res.role) document.getElementById('job-role').value = res.role;
    if (res.location) document.getElementById('job-location').value = res.location;
    if (res.posting_text) document.getElementById('job-posting').value = res.posting_text;
    setInlineResult('job-fetch-result', 'ok', `Fetched <strong>${esc(res.company)}</strong> — ${esc(res.role)}.`);
  } catch (e) {
    setInlineResult('job-fetch-result', 'err', `Fetch error: ${esc(e.message)}`);
  }
}

async function addJob(buildFormAfter = false) {
  try {
    const daysVal = document.getElementById('job-days').value;
    const res = await api('/api/jobs', {
      method: 'POST',
      body: JSON.stringify({
        company: document.getElementById('job-company').value.trim(),
        role: document.getElementById('job-role').value.trim(),
        url: document.getElementById('job-url').value.trim(),
        location: document.getElementById('job-location').value.trim(),
        days_old: daysVal ? parseInt(daysVal, 10) : null,
        stage: document.getElementById('job-stage').value,
        posting_text: document.getElementById('job-posting').value.trim(),
      }),
    });
    toast(`Imported & scored ${res.job.company} (Tier ${res.assessment.fit_tier})!`);
    ['job-company', 'job-role', 'job-url', 'job-location', 'job-posting'].forEach(id => { document.getElementById(id).value = ''; });
    if (buildFormAfter) await planFormForJob(res.id);
    else refreshAll();
  } catch (e) { toast(e.message); }
}

async function loadDorks() {
  const roles = encodeURIComponent(document.getElementById('dork-roles').value.trim());
  const loc = encodeURIComponent(document.getElementById('dork-loc').value.trim());
  try {
    const data = await api(`/api/dorks?roles=${roles}&location=${loc}&hours=48`);
    document.getElementById('dorks-output').innerHTML = data.queries.map(q => `
      <div style="border:2px solid #111;padding:6px 8px;margin-bottom:6px;background:#FFFDF8;display:flex;justify-content:space-between;align-items:center;">
        <span class="mono" style="font-size:0.75rem;">${esc(q.board)}</span>
        <a class="btn btn-sm btn-lime" href="${esc(safeUrl(q.fresh_google_url))}" target="_blank" rel="noopener noreferrer">Open &nearr;</a>
      </div>
    `).join('');
  } catch (e) { toast(e.message); }
}

/* ==================== MAILBOX & FOLLOW-UPS ==================== */

function populateJobDropdowns() {
  const jobs = STATE.jobs || [];
  ['form-job-id', 'mail-job-id'].forEach((id) => {
    const sel = document.getElementById(id);
    if (!sel || sel.tagName !== 'SELECT') return;
    const prev = sel.value;
    const placeholder = id === 'form-job-id'
      ? (jobs.length ? '— Select a tracked job —' : '— No tracked jobs yet —')
      : '— No linked job (optional) —';
    sel.innerHTML = `<option value="">${placeholder}</option>` + jobs.map(j =>
      `<option value="${esc(j.id)}">${esc(j.company)} — ${esc(j.role)} [Tier ${esc(j.fit_tier || '?')}]</option>`
    ).join('');
    if (prev && jobs.some(j => j.id === prev)) sel.value = prev;
    else if (id === 'form-job-id' && jobs.length === 1) sel.value = jobs[0].id;
  });
}

function renderMailConfig(cfg) {
  const badge = document.getElementById('mail-cfg-status');
  if (!badge) return;
  badge.textContent = cfg.configured ? `${(cfg.provider || '').toUpperCase()} CONNECTED` : 'NOT CONNECTED';
  badge.className = `tag ${cfg.configured ? 'tag-lime' : 'tag-coral'}`;
}

function jumpToEmails(flt) {
  switchView('mailbox');
  const btn = document.querySelector(`#email-filter-tabs .subtab[data-efilter="${flt}"]`);
  filterEmails(flt, btn);
}

function filterEmails(flt, btn) {
  STATE.emailFilter = flt;
  document.querySelectorAll('#email-filter-tabs .subtab').forEach(b => b.classList.remove('active'));
  if (btn) btn.classList.add('active');
  renderEmails();
}

async function queueEmail() {
  try {
    const res = await api('/api/emails/queue', {
      method: 'POST',
      body: JSON.stringify({
        recipient_email: document.getElementById('mail-to').value.trim(),
        recipient_name: document.getElementById('mail-name').value.trim(),
        subject: document.getElementById('mail-subject').value.trim(),
        body: document.getElementById('mail-body').value.trim(),
        job_id: document.getElementById('mail-job-id').value.trim(),
      }),
    });
    setInlineResult('mail-action-result', 'ok', `Queued Draft #${res.email_id} (MX: <strong>${esc(res.mx.gateway)}</strong>). Review &amp; click <strong>Approve</strong> below before sending.`);
    refreshAll();
  } catch (e) { setInlineResult('mail-action-result', 'err', esc(e.message)); }
}

async function approveEmail(id) {
  try {
    await api(`/api/emails/${id}/approve`, { method: 'POST', body: '{}' });
    toast(`Approved Email #${id}.`);
    refreshAll();
  } catch (e) { toast(e.message); }
}

async function markEmailSent(id) {
  try {
    await api(`/api/emails/${id}/mark-sent`, { method: 'POST', body: '{}' });
    refreshAll();
  } catch (e) { toast(e.message); }
}

async function sendApprovedNow(dry_run) {
  try {
    const res = await api('/api/emails/send', { method: 'POST', body: JSON.stringify({ dry_run }) });
    setInlineResult('mail-action-result', 'ok', esc(res.message || `${dry_run ? 'DRY-RUN' : 'SENT'}: ${(res.sent || []).length} email(s).`));
    refreshAll();
  } catch (e) { setInlineResult('mail-action-result', 'err', esc(e.message)); }
}

async function scanInboxNow() {
  setInlineResult('mail-action-result', 'warn', 'Scanning connected mailbox...');
  try {
    const res = await api('/api/emails/scan-inbox', { method: 'POST', body: JSON.stringify({ days: 14 }) });
    setInlineResult('mail-action-result', res.status === 'not_configured' ? 'warn' : 'ok', esc(res.message || `Scanned inbox: ${(res.new_replies || []).length} job reply(s) matched.`));
    refreshAll();
  } catch (e) { setInlineResult('mail-action-result', 'err', esc(e.message)); }
}

async function runFollowupCheck() {
  try {
    const res = await api('/api/automation/run-now', { method: 'POST', body: '{}' });
    const fup = (res.followups && res.followups.queued_followups) || [];
    setInlineResult('mail-action-result', 'ok', `Drafted ${fup.length} contextual follow-up(s) into Drafts Pending Approval.`);
    refreshAll();
  } catch (e) { toast(e.message); }
}

async function findHiringManagerEmail() {
  try {
    const res = await api('/api/email-find', {
      method: 'POST',
      body: JSON.stringify({
        first: document.getElementById('ef-first').value.trim(),
        last: document.getElementById('ef-last').value.trim(),
        domain: document.getElementById('ef-domain').value.trim(),
      }),
    });
    const mx = res.mx || {};
    document.getElementById('ef-output').innerHTML = `
      <div class="mono" style="margin-bottom:6px;"><strong>MX:</strong> <span class="tag ${mx.valid_mx ? 'tag-lime' : 'tag-coral'}">${esc(mx.gateway)}</span></div>
      <div class="mono" style="font-size:0.72rem;color:#B00020;margin-bottom:6px;">${esc(res.warning || '')}</div>
      <div class="btn-row">
        ${(res.permutations || []).map(p => `<button type="button" class="btn btn-sm btn-yellow" onclick="document.getElementById('mail-to').value='${esc(p.email)}'">${esc(p.email)}</button>`).join('')}
      </div>
    `;
  } catch (e) { toast(e.message); }
}

function renderEmails() {
  const rows = STATE.emails.filter(e => {
    if (STATE.emailFilter === 'all') return true;
    if (STATE.emailFilter === 'pending_approval') return ['pending_approval', 'needs_review'].includes(e.status);
    return e.direction === STATE.emailFilter;
  });
  const tbody = document.getElementById('emails-tbody');
  if (!tbody) return;
  tbody.innerHTML = rows.length ? rows.map(e => `
    <tr>
      <td class="mono">#${e.id}<div><span class="tag">${esc(e.direction)}</span></div></td>
      <td>
        <strong>${esc(e.direction === 'inbound_reply' ? e.sender_email : e.recipient_email)}</strong>
        <div>${esc(e.subject)}</div>
        <div class="mono" style="font-size:0.72rem;">${esc(e.sent_or_received_at)}</div>
      </td>
      <td class="mono">
        <span class="tag tag-blue">${esc(e.classification)}</span>
        ${e.classification_confidence ? `<div>Conf: ${esc(e.classification_confidence)}</div>` : ''}
      </td>
      <td>
        <div class="mono" style="max-width:340px;white-space:pre-wrap;font-size:0.76rem;">${esc((e.body || '').slice(0, 260))}</div>
        ${(e.facts_used || []).length ? `<div style="margin-top:4px;"><span class="tag tag-black">FACTS: #${e.facts_used.join(', #')}</span></div>` : ''}
      </td>
      <td>
        <span class="tag ${e.status === 'needs_review' ? 'tag-coral' : ''}">${esc(e.status)}</span>
        ${['pending_approval', 'needs_review'].includes(e.status) ? `<div style="margin-top:6px;"><button class="btn btn-sm btn-lime" onclick="approveEmail(${e.id})">Approve</button></div>` : ''}
        ${e.status === 'opened_in_thunderbird' ? `<div style="margin-top:6px;"><button class="btn btn-sm btn-lime" onclick="markEmailSent(${e.id})">Mark Sent</button></div>` : ''}
      </td>
    </tr>
  `).join('') : '<tr><td colspan="5"><div class="empty-state">No emails in this view.</div></td></tr>';
}

/* ==================== VERIFIED ATS FORM PREPARATION ==================== */

async function launchCDPBrowser() {
  setInlineResult('form-action-result', 'warn', 'Checking isolated loopback Chrome CDP session...');
  try {
    const res = await api('/api/forms/launch-browser', { method: 'POST', body: '{}' });
    if (res.ready) setInlineResult('form-action-result', 'ok', `Isolated Chrome CDP session ready (${esc(res.browser || '127.0.0.1:9222')}).`);
    else setInlineResult('form-action-result', 'warn', `${esc(res.error)}`);
  } catch (e) { setInlineResult('form-action-result', 'err', esc(e.message)); }
}

async function planFormForJob(job_id) {
  try {
    await api('/api/forms/plan', { method: 'POST', body: JSON.stringify({ job_id }) });
    toast(`Built verified form plan for ${job_id}`);
    await refreshAll();
    switchView('forms');
  } catch (e) { toast(e.message); }
}

async function createFormPlan() {
  const job_id = document.getElementById('form-job-id').value.trim();
  const form_url = document.getElementById('form-url').value.trim();
  if (!job_id) return toast('Select a tracked job first.');
  try {
    const res = await api('/api/forms/plan', { method: 'POST', body: JSON.stringify({ job_id, form_url }) });
    setInlineResult('form-action-result', 'ok', `Built Verified Form Plan <strong>#${res.id}</strong> (${(res.field_plan || []).length} approved fields). Final Submit always stays manual.`);
    refreshAll();
  } catch (e) { setInlineResult('form-action-result', 'err', esc(e.message)); }
}

function copyFormScript(id) {
  const fm = (STATE.forms || []).find(f => f.id === id);
  if (!fm || !fm.autofill_script) return;
  copyText(fm.autofill_script);
  STATE.formResults[id] = { kind: 'ok', html: '<strong>Verified Autofill Script Copied!</strong> Paste into DevTools Console on the application page.' };
  renderForms();
}

async function executeFormCDP(id) {
  STATE.formResults[id] = { kind: 'warn', html: `Running confidence-scored CDP fill & read-back verification for Form #${id}...` };
  renderForms();
  try {
    const res = await api(`/api/forms/${id}/execute`, { method: 'POST', body: '{}' });
    if (res.status === 'filled_pending_submit') {
      STATE.formResults[id] = {
        kind: 'ok',
        html: `<strong>Read-Back Verified ${(res.filled_fields || []).length} field(s)</strong> · ${(res.missed_fields || []).length} flagged for manual review. Inspect your browser tab &amp; click Submit manually when ready.`,
      };
    } else {
      STATE.formResults[id] = { kind: 'warn', html: esc(res.message || res.status) };
    }
    await refreshAll();
  } catch (e) {
    STATE.formResults[id] = { kind: 'err', html: esc(e.message) };
    renderForms();
  }
}

function renderForms() {
  const cdpBanner = document.getElementById('form-cdp-status');
  if (cdpBanner) {
    cdpBanner.innerHTML = STATE.browserCdpAvailable
      ? `<div class="banner ok"><span><strong>2 VERIFIED AUTOFILL MODES:</strong> Universal Bookmarklet (Firefox/Chrome/Edge/Safari) + Isolated Chrome CDP (${esc(STATE.detectedBrowser)}). Ambiguous fields are never guessed.</span></div>`
      : `<div class="banner warn"><span><strong>UNIVERSAL BOOKMARKLET ACTIVE:</strong> Drag the green button onto your Bookmarks Bar (or copy the Console Script) to fill forms safely in Firefox, Safari, Edge, or Chrome.</span></div>`;
  }

  const container = document.getElementById('forms-container');
  if (!STATE.forms.length) {
    container.innerHTML = '<div class="card"><div class="empty-state">No form plans yet. Pick a tracked job above and click Build Verified Form Plan.</div></div>';
    return;
  }

  container.innerHTML = STATE.forms.map(fm => {
    const openUrl = safeUrl(fm.form_url);
    const resBox = STATE.formResults[fm.id];
    const vReport = fm.verification_report || [];
    return `
      <div class="card">
        <div class="card-header">
          <div>
            <h2 class="card-title">Form #${fm.id} // ${esc(fm.job_id)} <span class="tag tag-blue">${esc(fm.ats_type)}</span></h2>
            <div class="mono" style="font-size:0.75rem;margin-top:4px;">
              ${openUrl ? `<a href="${esc(openUrl)}" target="_blank" rel="noopener noreferrer">${esc(openUrl)} &nearr;</a>` : ''}
              | STATUS: <strong>${esc(fm.status)}</strong> | FACTS USED: #${(fm.facts_used || []).join(', #') || 'none'}
            </div>
          </div>
          <button class="btn btn-sm btn-yellow" onclick="markSubmittedModal('${esc(fm.job_id)}')">Confirm Manual Submission</button>
        </div>

        <div style="border:2px solid #111;background:#FFFDF0;padding:12px;margin-bottom:12px;">
          <div class="btn-row">
            ${openUrl ? `<a class="btn btn-sm btn-yellow" href="${esc(openUrl)}" target="_blank" rel="noopener noreferrer">1. Open Application Page &nearr;</a>` : ''}
            ${fm.autofill_bookmarklet ? `<a class="bookmarklet-pill" href="${esc(fm.autofill_bookmarklet)}" onclick="event.preventDefault();toast('Drag onto your Bookmarks Bar, then click it on the job application page!');">&#9889; 2. Drag to Bookmarks: Verified Fill #${fm.id}</a>` : ''}
            <button type="button" class="btn btn-sm btn-blue" onclick="copyFormScript(${fm.id})">Copy Console Script</button>
            <button type="button" class="btn btn-sm btn-black" onclick="executeFormCDP(${fm.id})">Run Chrome CDP + Verify</button>
          </div>
        </div>

        ${resBox ? `<div class="inline-result ${resBox.kind}">${resBox.html}</div>` : ''}
        ${(fm.knockout_warnings || []).map(w => `<div class="inline-result warn">${esc(w)}</div>`).join('')}

        ${vReport.length ? `
          <div style="border:2px solid #111;padding:10px;margin-bottom:12px;background:#FFFDF8;" class="mono">
            <strong>POST-FILL VERIFICATION REPORT:</strong>
            ${vReport.map(vr => `<div>[${esc((vr.status || '').toUpperCase())}] <strong>${esc(vr.field)}</strong> ${vr.matched_label ? `(&rarr; "${esc(vr.matched_label)}")` : ''} ${vr.reason ? `— ${esc(vr.reason)}` : ''}</div>`).join('')}
          </div>
        ` : ''}

        <div class="table-wrap">
          <table>
            <thead><tr><th>Field</th><th>Approved Answer</th><th>Provenance</th><th>Quick Copy</th></tr></thead>
            <tbody>
              ${(fm.field_plan || []).length ? (fm.field_plan || []).map(fld => `
                <tr>
                  <td><strong>${esc(fld.field)}</strong></td>
                  <td class="mono">${esc(fld.value)}</td>
                  <td class="mono">${esc(fld.type)} ${fld.fact_id ? `<span class="tag tag-lime">FACT #${fld.fact_id}</span>` : ''}</td>
                  <td><button type="button" class="btn btn-sm btn-lime" onclick="copyText(${JSON.stringify(String(fld.value || ''))})">Copy</button></td>
                </tr>
              `).join('') : '<tr><td colspan="4"><div class="empty-state">No approved `form_fill` facts yet.</div></td></tr>'}
            </tbody>
          </table>
        </div>
        ${(fm.files_attached || []).length ? `<div style="margin-top:10px;" class="mono"><strong>LABEL-MAPPED FILES:</strong> ${fm.files_attached.map(f => `<span class="tag tag-yellow">${esc(f.label)}: ${esc(f.path)}</span> <button type="button" class="btn btn-sm" onclick="copyText(${JSON.stringify(f.path)})">Copy Path</button>`).join(' ')}</div>` : ''}
        ${fm.screenshot_path ? `<img class="screenshot-preview" src="/api/files/screenshots/${esc(fm.screenshot_path.split('/').pop())}" alt="Pre-Submit Verification Screenshot" />` : ''}
      </div>
    `;
  }).join('');
}

refreshAll();
