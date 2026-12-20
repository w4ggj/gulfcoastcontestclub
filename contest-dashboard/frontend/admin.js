'use strict';

const API = '';   // same-origin; relative URLs

// ── Auth ────────────────────────────────────────────────────────────────────
let _token = sessionStorage.getItem('gccc_admin_token') || '';

function showLogin() {
  el('login-overlay').classList.remove('hidden');
}
function hideLogin() {
  el('login-overlay').classList.add('hidden');
}

window.handleLogin = async function(e) {
  e.preventDefault();
  const pw = el('login-pw').value;
  const errEl = el('login-error');
  errEl.style.display = 'none';
  try {
    const res = await fetch('/api/auth/login', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ password: pw }),
    });
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      throw new Error(data.detail || 'Login failed');
    }
    const data = await res.json();
    _token = data.token;
    sessionStorage.setItem('gccc_admin_token', _token);
    hideLogin();
    await loadContests();
    await loadEvents();
  } catch (err) {
    errEl.textContent = err.message;
    errEl.style.display = 'block';
  }
};

window.handleLogout = async function() {
  try {
    await fetch('/api/auth/logout', {
      method: 'POST',
      headers: { 'Authorization': 'Bearer ' + _token },
    });
  } catch (_) {}
  _token = '';
  sessionStorage.removeItem('gccc_admin_token');
  showLogin();
};

// ── Boot ────────────────────────────────────────────────────────────────────
(async function init() {
  // Check if we have a valid stored token
  if (_token) {
    try {
      const res = await fetch('/api/auth/check', {
        headers: { 'Authorization': 'Bearer ' + _token },
      });
      if (res.ok) {
        hideLogin();
        await loadContests();
        await loadEvents();
        return;
      }
    } catch (_) {}
  }
  // No valid token — clear stale one and show login
  _token = '';
  sessionStorage.removeItem('gccc_admin_token');
  showLogin();
})();

// ── Contest list ────────────────────────────────────────────────────────────
async function loadContests() {
  let contests;
  try {
    contests = await api('/api/contests');
  } catch (e) {
    el('contest-list-upcoming').innerHTML = `<p class="muted">Could not load contests: ${e.message}</p>`;
    return;
  }

  // Populate station-setup contest selector
  const sel = el('st-contest');
  sel.innerHTML = '<option value="">— select —</option>' +
    contests.map(c => `<option value="${c.id}">${esc(c.name)} (${c.year})</option>`).join('');

  // Live banner
  const live = contests.find(c => c.status === 'live');
  if (live) {
    el('live-banner').classList.remove('hidden');
    el('live-banner-text').textContent = `Live: ${live.name}`;
    window._liveContestId = live.id;
  } else {
    el('live-banner').classList.add('hidden');
  }

  if (!contests.length) {
    el('contest-list-upcoming').innerHTML = '<p class="muted">No contests yet. Create one above.</p>';
    el('contest-list-completed').innerHTML = '<p class="muted">None yet.</p>';
    return;
  }

  // Split into upcoming/active vs completed
  const now = new Date();
  const upcoming = [];
  const completed = [];
  for (const c of contests) {
    if (c.status === 'complete') {
      completed.push(c);
    } else {
      upcoming.push(c);
    }
  }

  // Sort upcoming by start_utc ascending (soonest first)
  upcoming.sort((a, b) => {
    const da = a.start_utc ? new Date(a.start_utc.endsWith('Z') ? a.start_utc : a.start_utc + 'Z') : new Date('9999');
    const db = b.start_utc ? new Date(b.start_utc.endsWith('Z') ? b.start_utc : b.start_utc + 'Z') : new Date('9999');
    return da - db;
  });

  // Sort completed by end_utc descending (most recent first)
  completed.sort((a, b) => {
    const da = a.end_utc ? new Date(a.end_utc.endsWith('Z') ? a.end_utc : a.end_utc + 'Z') : new Date(0);
    const db = b.end_utc ? new Date(b.end_utc.endsWith('Z') ? b.end_utc : b.end_utc + 'Z') : new Date(0);
    return db - da;
  });

  function renderContest(c) {
    const actions = [];
    actions.push(`<button class="btn btn-outline btn-sm" onclick="editContest(${c.id})">Edit</button>`);
    if (c.status === 'draft') {
      actions.push(`<button class="btn btn-success btn-sm" onclick="startContest(${c.id})">Start</button>`);
    }
    if (c.status === 'live') {
      actions.push(`<button class="btn btn-danger btn-sm" onclick="completeContest(${c.id})">Complete</button>`);
    }
    if (c.status !== 'live') {
      actions.push(`<button class="btn btn-danger btn-sm" onclick="deleteContest(${c.id}, '${esc(c.name).replace(/'/g, "\\'")}')">Delete</button>`);
    }
    let timeLine = '';
    if (c.start_utc) {
      const s = new Date(c.start_utc.endsWith('Z') ? c.start_utc : c.start_utc + 'Z');
      const fmt = d => d.toLocaleDateString('en-US', {month:'short', day:'numeric'}) + ' ' +
                        d.toLocaleTimeString('en-US', {hour:'numeric', minute:'2-digit'});
      timeLine = fmt(s);
      if (c.end_utc) {
        const e = new Date(c.end_utc.endsWith('Z') ? c.end_utc : c.end_utc + 'Z');
        timeLine += ' – ' + fmt(e);
      }
    }
    const partToggle = c.status !== 'complete'
      ? `<label class="part-toggle" title="Show the red &quot;GCCC Participating&quot; pill for this contest on the public calendar"
                style="display:inline-flex; align-items:center; gap:5px; font-size:12px; font-weight:600; color:${c.participating ? '#a20000' : 'var(--text-muted, #667)'}; cursor:pointer; margin-right:6px;">
           <input type="checkbox" ${c.participating ? 'checked' : ''} onchange="toggleParticipating(${c.id}, this.checked)"> GCCC participating
         </label>`
      : '';
    return `<div class="contest-item">
      <div class="contest-item-info">
        <span class="contest-item-name">${esc(c.name)}</span>
        <span class="contest-item-meta">${c.year} · ${esc(c.location || '')} · ${esc(c.station_callsign || '')} · ${esc(c.category || '')}${timeLine ? ' · ' + timeLine : ''}</span>
      </div>
      <div class="contest-item-actions">
        ${partToggle}
        <span class="status-badge status-${c.status}">${c.status}</span>
        ${actions.join('')}
      </div>
    </div>`;
  }

  el('contest-list-upcoming').innerHTML = upcoming.length
    ? upcoming.map(renderContest).join('')
    : '<p class="muted">No upcoming contests.</p>';

  el('contest-list-completed').innerHTML = completed.length
    ? completed.map(renderContest).join('')
    : '<p class="muted">No completed contests yet.</p>';
}

// ── Create contest ───────────────────────────────────────────────────────────
window.createContest = async function() {
  const body = {
    name:             val('f-name'),
    contest_type:     val('f-type'),
    year:             parseInt(val('f-year'), 10),
    location:         val('f-location') || undefined,
    station_callsign: val('f-callsign') || undefined,
    category:         val('f-category') || undefined,
    start_utc:        val('f-start')    || undefined,
    end_utc:          val('f-end')      || undefined,
    notes:            val('f-notes')    || undefined,
  };
  if (!body.name || !body.contest_type || !body.year) {
    toast('Name, Contest Type, and Year are required.', 'err'); return;
  }
  try {
    const r = await api('/api/contests', { method: 'POST', body });
    toast(`Contest created (id=${r.id})`, 'ok');
    await loadContests();
  } catch (e) {
    toast(e.message, 'err');
  }
};

// ── Lifecycle ────────────────────────────────────────────────────────────────
window.startContest = async function(id) {
  try {
    await api(`/api/contests/${id}/start`, { method: 'POST' });
    toast('Contest is now LIVE. Packets will be captured.', 'ok');
    await loadContests();
  } catch (e) {
    toast(e.message, 'err');
  }
};

window.completeContest = async function(id) {
  const cid = id ?? window._liveContestId;
  if (!cid) { toast('No live contest to complete.', 'err'); return; }
  if (!confirm('Mark this contest as complete? This closes capture and syncs to Supabase.')) return;
  try {
    const r = await api(`/api/contests/${cid}/complete`, { method: 'POST' });
    const rec = r.reconciliation;
    const msg = rec?.status === 'synced'
      ? `Complete ✓ — synced ${rec.local_qsos}/${rec.remote_qsos} QSOs to Supabase.`
      : rec?.status === 'no_mirror'
      ? 'Complete ✓ — no Supabase mirror configured.'
      : `Complete — reconciliation: ${JSON.stringify(rec)}`;
    toast(msg, 'ok');
    el('live-banner').classList.add('hidden');
    await loadContests();
  } catch (e) {
    toast(e.message, 'err');
  }
};

// ── Station setup ────────────────────────────────────────────────────────────
window.addStation = async function() {
  const contestId = val('st-contest');
  if (!contestId) { toast('Select a contest first.', 'err'); return; }
  const body = {
    station_name:   val('st-name'),
    position_label: val('st-label'),
    rig:            val('st-rig')   || undefined,
    antenna:        val('st-ant')   || undefined,
    bands:          val('st-bands') || undefined,
    note:           val('st-note')  || undefined,
  };
  if (!body.station_name || !body.position_label) {
    toast('Station Name and Position Label are required.', 'err'); return;
  }
  try {
    await api(`/api/contests/${contestId}/stations`, { method: 'POST', body });
    toast('Station saved.', 'ok');
  } catch (e) {
    toast(e.message, 'err');
  }
};

// ── Edit contest ────────────────────────────────────────────────────────────
window.editContest = async function(id) {
  let data;
  try {
    data = await api(`/api/contests/${id}`);
  } catch (e) {
    toast(e.message, 'err'); return;
  }
  const c = data.contest;
  // Populate edit modal fields
  el('edit-id').value        = c.id;
  el('e-name').value         = c.name || '';
  el('e-type').value         = c.contest_type || '';
  el('e-year').value         = c.year || '';
  el('e-location').value     = c.location || '';
  el('e-callsign').value     = c.station_callsign || '';
  el('e-category').value     = c.category || '';
  el('e-start').value        = (c.start_utc || '').replace('Z','').slice(0,16);
  el('e-end').value          = (c.end_utc || '').replace('Z','').slice(0,16);
  el('e-notes').value        = c.notes || '';
  el('edit-modal').classList.remove('hidden');
};

window.saveContest = async function() {
  const id = el('edit-id').value;
  const body = {};
  const f = (fld, id_) => { const v = val(id_); if (v) body[fld] = v; };
  f('name', 'e-name');
  f('contest_type', 'e-type');
  const yr = val('e-year');
  if (yr) body.year = parseInt(yr, 10);
  f('location', 'e-location');
  f('station_callsign', 'e-callsign');
  f('category', 'e-category');
  f('start_utc', 'e-start');
  f('end_utc', 'e-end');
  f('notes', 'e-notes');

  try {
    await api(`/api/contests/${id}`, { method: 'PUT', body });
    toast('Contest updated.', 'ok');
    el('edit-modal').classList.add('hidden');
    await loadContests();
  } catch (e) {
    toast(e.message, 'err');
  }
};

window.closeEditModal = function() {
  el('edit-modal').classList.add('hidden');
};

// ── GCCC participating toggle ────────────────────────────────────────────────
window.toggleParticipating = async function(id, checked) {
  try {
    await api(`/api/contests/${id}`, { method: 'PUT', body: { participating: checked } });
    toast(checked
      ? 'Marked GCCC participating — the red pill will show on the public calendar shortly.'
      : 'Removed GCCC participating — red pill cleared from the public calendar.', 'ok');
    await loadContests();
  } catch (e) {
    toast(e.message, 'err');
    await loadContests();  // revert the checkbox to the stored state
  }
};

// ── Delete contest ──────────────────────────────────────────────────────────
window.deleteContest = async function(id, name) {
  if (!confirm(`Delete contest "${name}"? This removes ALL contacts, scores, and station data for this contest. This cannot be undone.`)) return;
  try {
    await api(`/api/contests/${id}`, { method: 'DELETE' });
    toast('Contest deleted.', 'ok');
    await loadContests();
  } catch (e) {
    toast(e.message, 'err');
  }
};

// ── Events (non-contest) ──────────────────────────────────────────────────────
async function loadEvents() {
  let events;
  try {
    events = await api('/api/events');
  } catch (e) {
    el('event-list').innerHTML = `<p class="muted">Could not load events: ${e.message}</p>`;
    return;
  }
  const now = Date.now();
  const toD = s => new Date(s.endsWith('Z') ? s : s + 'Z');
  // Keep events that haven't fully ended more than a day ago; soonest first.
  const upcoming = events
    .filter(ev => {
      const ref = ev.end_utc || ev.start_utc;
      return !ref || toD(ref).getTime() >= now - 86400000;
    })
    .sort((a, b) => {
      const da = a.start_utc ? toD(a.start_utc) : new Date('9999');
      const db = b.start_utc ? toD(b.start_utc) : new Date('9999');
      return da - db;
    });
  el('event-list').innerHTML = upcoming.length
    ? upcoming.map(renderEvent).join('')
    : '<p class="muted">No events yet. Create one above.</p>';
}

function renderEvent(ev) {
  let timeLine = '';
  if (ev.start_utc) {
    const s = new Date(ev.start_utc.endsWith('Z') ? ev.start_utc : ev.start_utc + 'Z');
    const fmt = d => d.toLocaleDateString('en-US', {month:'short', day:'numeric'}) + ' ' +
                     d.toLocaleTimeString('en-US', {hour:'numeric', minute:'2-digit'});
    timeLine = fmt(s);
    if (ev.end_utc) {
      const e = new Date(ev.end_utc.endsWith('Z') ? ev.end_utc : ev.end_utc + 'Z');
      timeLine += ' – ' + fmt(e);
    }
  }
  const meta = [esc(ev.location || ''), timeLine].filter(Boolean).join(' · ');
  const color = ev.participating ? '#a20000' : 'var(--text-muted, #667)';
  const featured = ev.participating
    ? '<span class="status-badge" style="background:#c0202a;color:#fff;">Featured</span>' : '';
  return `<div class="contest-item">
    <div class="contest-item-info">
      <span class="contest-item-name">${esc(ev.title)}</span>
      <span class="contest-item-meta">${meta}</span>
    </div>
    <div class="contest-item-actions">
      <label class="part-toggle" title="Feature this event on the home page"
             style="display:inline-flex; align-items:center; gap:5px; font-size:12px; font-weight:600; color:${color}; cursor:pointer; margin-right:6px;">
        <input type="checkbox" ${ev.participating ? 'checked' : ''} onchange="toggleEventParticipating(${ev.id}, this.checked)"> Home page
      </label>
      ${featured}
      <button class="btn btn-outline btn-sm" onclick="editEvent(${ev.id})">Edit</button>
      <button class="btn btn-danger btn-sm" onclick="deleteEvent(${ev.id}, '${esc(ev.title).replace(/'/g, "\\'")}')">Delete</button>
    </div>
  </div>`;
}

window.createEvent = async function() {
  const body = {
    title:     val('ev-title'),
    start_utc: val('ev-start')    || undefined,
    end_utc:   val('ev-end')      || undefined,
    location:  val('ev-location') || undefined,
    notes:     val('ev-notes')    || undefined,
    participating: el('ev-featured').checked || undefined,
  };
  if (!body.title) { toast('Event title is required.', 'err'); return; }
  if (!body.start_utc) { toast('Start date/time is required.', 'err'); return; }
  try {
    await api('/api/events', { method: 'POST', body });
    toast('Event created — it will show on the public calendar shortly.', 'ok');
    ['ev-title','ev-start','ev-end','ev-location','ev-notes'].forEach(id => { if (el(id)) el(id).value = ''; });
    el('ev-featured').checked = false;
    await loadEvents();
  } catch (e) {
    toast(e.message, 'err');
  }
};

window.toggleEventParticipating = async function(id, checked) {
  try {
    await api(`/api/events/${id}`, { method: 'PUT', body: { participating: checked } });
    toast(checked ? 'Event featured on the home page.' : 'Event removed from the home page.', 'ok');
    await loadEvents();
  } catch (e) {
    toast(e.message, 'err');
    await loadEvents();
  }
};

window.editEvent = async function(id) {
  let events;
  try { events = await api('/api/events'); } catch (e) { toast(e.message, 'err'); return; }
  const ev = events.find(x => x.id === id);
  if (!ev) { toast('Event not found.', 'err'); return; }
  el('eev-id').value       = ev.id;
  el('eev-title').value    = ev.title || '';
  el('eev-start').value    = (ev.start_utc || '').replace('Z','').slice(0,16);
  el('eev-end').value      = (ev.end_utc || '').replace('Z','').slice(0,16);
  el('eev-location').value = ev.location || '';
  el('eev-notes').value    = ev.notes || '';
  el('eev-featured').checked = !!ev.participating;
  el('event-edit-modal').classList.remove('hidden');
};

window.saveEvent = async function() {
  const id = el('eev-id').value;
  const body = {
    title:     val('eev-title')    || undefined,
    start_utc: val('eev-start')    || undefined,
    end_utc:   val('eev-end')      || undefined,
    location:  val('eev-location') || undefined,
    notes:     val('eev-notes')    || undefined,
    participating: el('eev-featured').checked,
  };
  try {
    await api(`/api/events/${id}`, { method: 'PUT', body });
    toast('Event updated.', 'ok');
    el('event-edit-modal').classList.add('hidden');
    await loadEvents();
  } catch (e) {
    toast(e.message, 'err');
  }
};

window.closeEventEditModal = function() {
  el('event-edit-modal').classList.add('hidden');
};

window.deleteEvent = async function(id, title) {
  if (!confirm(`Delete event "${title}"? This removes it from the public calendar.`)) return;
  try {
    await api(`/api/events/${id}`, { method: 'DELETE' });
    toast('Event deleted.', 'ok');
    await loadEvents();
  } catch (e) {
    toast(e.message, 'err');
  }
};

// ── Helpers ──────────────────────────────────────────────────────────────────
function el(id) { return document.getElementById(id); }
function val(id) { return (el(id)?.value ?? '').trim(); }
function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}

async function api(path, opts = {}) {
  const headers = { 'Content-Type': 'application/json' };
  if (_token) headers['Authorization'] = 'Bearer ' + _token;
  const options = {
    method: opts.method || 'GET',
    headers,
  };
  if (opts.body) options.body = JSON.stringify(opts.body);
  const res = await fetch(path, options);
  if (res.status === 401) {
    // Token expired or invalid — force re-login
    _token = '';
    sessionStorage.removeItem('gccc_admin_token');
    showLogin();
    throw new Error('Session expired — please log in again');
  }
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(err.detail || res.statusText);
  }
  return res.json();
}

function toast(msg, type = 'ok') {
  const area = el('toast-area');
  const div  = document.createElement('div');
  div.className = `toast toast-${type}`;
  div.textContent = msg;
  area.appendChild(div);
  setTimeout(() => div.remove(), 4000);
}

// ── ContestClock Import ─────────────────────────────────────────────────────

window.fetchContestClock = async function() {
  const mode = val('import-mode');
  const days = parseInt(val('import-range'), 10) || 90;
  const statusEl = el('import-status');
  const resultsEl = el('import-results');
  const listEl = el('import-list');

  statusEl.style.display = 'block';
  statusEl.textContent = 'Fetching contests from contestclock.com…';
  resultsEl.style.display = 'none';

  // Build date range
  const now = new Date();
  const from = now.toISOString().slice(0, 10);
  const to = new Date(now.getTime() + days * 86400000).toISOString().slice(0, 10);

  let url = `https://contestclock.com/api/contests?from=${from}&to=${to}`;

  try {
    const res = await fetch(url);
    if (!res.ok) throw new Error(`contestclock.com returned ${res.status}`);
    const data = await res.json();

    let contests = data.occurrences || [];

    // Filter by mode if selected
    if (mode) {
      contests = contests.filter(c => {
        const modes = (c.modes || []).concat(c.mode_families || []);
        return modes.some(m => m.toUpperCase() === mode.toUpperCase());
      });
    }

    if (!contests.length) {
      statusEl.textContent = `No ${mode || ''} contests found in the next ${days} days.`;
      return;
    }

    // Check which contests already exist locally (by name + year)
    let existing = [];
    try {
      existing = await api('/api/contests');
    } catch (_) {}
    const existingKeys = new Set(existing.map(c => `${c.name.toLowerCase()}|${c.year}`));

    // Render results
    statusEl.textContent = `Found ${contests.length} contest${contests.length !== 1 ? 's' : ''}. Select which to import:`;
    resultsEl.style.display = 'block';
    el('import-select-all').checked = false;

    listEl.innerHTML = contests.map((c, i) => {
      const startD = new Date(c.start);
      const endD = new Date(c.end);
      const year = startD.getFullYear();
      const fmtDate = d => d.toLocaleDateString('en-US', {month:'short', day:'numeric'}) + ' ' +
                           d.toLocaleTimeString('en-US', {hour:'numeric', minute:'2-digit', hour12:true});
      const key = `${c.name.toLowerCase()}|${year}`;
      const alreadyExists = existingKeys.has(key);
      const modes = (c.modes || []).join(', ');
      const bands = (c.bands || []).join(', ');

      return `<div class="contest-item" style="opacity:${alreadyExists ? '0.5' : '1'}">
        <div style="display:flex; align-items:center; gap:0.75rem;">
          <input type="checkbox" class="import-cb" data-idx="${i}"
                 ${alreadyExists ? 'disabled title="Already exists"' : ''}>
          <div class="contest-item-info">
            <span class="contest-item-name">${esc(c.name)}</span>
            <span class="contest-item-meta">
              ${fmtDate(startD)} – ${fmtDate(endD)} ·
              ${esc(modes)} · ${esc(bands)}
              ${c.sponsor ? ' · ' + esc(c.sponsor) : ''}
              ${alreadyExists ? ' · <strong style="color:var(--text-muted);">Already imported</strong>' : ''}
            </span>
          </div>
        </div>
      </div>`;
    }).join('');

    // Store contest data for later import
    window._importContests = contests;

  } catch (err) {
    statusEl.textContent = 'Error: ' + err.message;
  }
};

window.toggleImportAll = function(checked) {
  document.querySelectorAll('.import-cb:not(:disabled)').forEach(cb => cb.checked = checked);
};

window.importSelected = async function() {
  const contests = window._importContests;
  if (!contests) return;

  const selected = [];
  document.querySelectorAll('.import-cb:checked').forEach(cb => {
    const idx = parseInt(cb.dataset.idx, 10);
    if (contests[idx]) selected.push(contests[idx]);
  });

  if (!selected.length) {
    toast('No contests selected.', 'err');
    return;
  }

  const statusEl = el('import-status');
  let imported = 0, failed = 0;

  for (const c of selected) {
    const startD = new Date(c.start);
    const year = startD.getFullYear();
    const mode = (c.modes && c.modes[0]) || 'MIXED';

    const body = {
      name: c.name,
      contest_type: mode,
      year: year,
      start_utc: c.start,
      end_utc: c.end,
      notes: [
        c.sponsor ? `Sponsor: ${c.sponsor}` : '',
        c.exchange ? `Exchange: ${c.exchange}` : '',
        c.rules_url ? `Rules: ${c.rules_url}` : '',
        c.bands ? `Bands: ${c.bands.join(', ')}` : '',
      ].filter(Boolean).join('\n'),
    };

    try {
      await api('/api/contests', { method: 'POST', body });
      imported++;
    } catch (e) {
      console.error(`Failed to import ${c.name}:`, e);
      failed++;
    }
  }

  const msg = `Imported ${imported} contest${imported !== 1 ? 's' : ''}${failed ? `, ${failed} failed` : ''}.`;
  toast(msg, failed ? 'err' : 'ok');
  statusEl.textContent = msg;

  // Refresh contests list and re-fetch to update "already imported" badges
  await loadContests();
  await fetchContestClock();
};
