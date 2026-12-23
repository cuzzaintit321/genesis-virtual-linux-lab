'use strict';

const $ = (id) => document.getElementById(id);

const ESC_MAP = {
  '&': '&amp;',
  '<': '&lt;',
  '>': '&gt;',
  '"': '&quot;',
  "'": '&#39;',
  '`': '&#96;',
};

const esc = (value) => String(value ?? '').replace(/[&<>"'`]/g, (ch) => ESC_MAP[ch]);

let labs = [];
let machines = [];
let challenges = [];
let activeKind = '';
let token = sessionStorage.getItem('genesis_token') || '';

function setNotice(message) {
  const banner = $('notice');
  if (!message) {
    banner.hidden = true;
    banner.textContent = '';
    return;
  }
  banner.textContent = message;
  banner.hidden = false;
}

function setToken() {
  const next = window.prompt('GENESIS API token (stored only in this tab)', token);
  if (next === null) {
    return;
  }
  token = next.trim();
  if (token) {
    sessionStorage.setItem('genesis_token', token);
  } else {
    sessionStorage.removeItem('genesis_token');
  }
  refresh();
}

async function api(url, method = 'GET', body) {
  const headers = { 'Content-Type': 'application/json' };
  if (token) {
    headers['x-genesis-token'] = token;
  }
  const resp = await fetch('/api' + url, {
    method,
    headers,
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!resp.ok) {
    const err = await resp.json().catch(() => ({ detail: resp.statusText }));
    const error = new Error(err.detail || 'Request failed');
    error.status = resp.status;
    throw error;
  }
  return resp.json();
}

function labOptions() {
  return labs
    .map((lab) => `<option value="${esc(lab.id)}">${esc(lab.name)}</option>`)
    .join('');
}

function showModal(kind) {
  activeKind = kind;
  if (kind !== 'lab' && !labs.length) {
    window.alert('Create a lab first.');
    return;
  }
  $('modalTitle').textContent =
    kind === 'lab'
      ? 'Create Lab'
      : kind === 'machine'
        ? 'Plan Virtual Machine'
        : 'Create Challenge';

  if (kind === 'lab') {
    $('fields').innerHTML =
      '<label>Name<input required name="name" minlength="2" maxlength="80"></label>' +
      '<label>Description<textarea name="description" maxlength="500"></textarea></label>';
  } else if (kind === 'machine') {
    $('fields').innerHTML =
      `<label>Lab<select name="lab_id">${labOptions()}</select></label>` +
      '<label>Machine name<input required name="name" placeholder="dev-ubuntu-01" minlength="3" maxlength="60" pattern="[a-zA-Z][a-zA-Z0-9_-]*"></label>' +
      '<label>Memory (MB)<input type="number" name="memory_mb" value="2048" min="512" max="32768"></label>' +
      '<label>vCPUs<input type="number" name="vcpus" value="2" min="1" max="16"></label>' +
      '<label>Disk (GB)<input type="number" name="disk_gb" value="20" min="5" max="200"></label>' +
      '<label>Local ISO path (on server)<input required name="iso_path" maxlength="500" placeholder="/var/lib/libvirt/images/ubuntu.iso"></label>';
  } else {
    $('fields').innerHTML =
      `<label>Lab<select name="lab_id">${labOptions()}</select></label>` +
      '<label>Title<input name="title" required minlength="3" maxlength="100"></label>' +
      '<label>Challenge instructions<textarea name="description" required minlength="3" maxlength="1200"></textarea></label>';
  }
  $('modal').showModal();
}

async function handleEditorSubmit(event) {
  event.preventDefault();
  const data = Object.fromEntries(new FormData(event.target));
  if (activeKind === 'machine') {
    for (const key of ['memory_mb', 'vcpus', 'disk_gb']) {
      data[key] = Number(data[key]);
    }
  }
  const endpoint =
    activeKind === 'lab'
      ? '/labs'
      : activeKind === 'machine'
        ? '/machines'
        : '/challenges';
  try {
    await api(endpoint, 'POST', data);
    $('modal').close();
    setNotice('');
    await refresh();
  } catch (err) {
    window.alert(err.message);
  }
}

async function vmAction(id, action) {
  if (!id || !['provision', 'start', 'shutdown'].includes(action)) {
    return;
  }
  const message =
    action === 'provision'
      ? 'Create a VM, new disk, and boot installer on this computer?'
      : `Confirm ${action} for this virtual machine?`;
  if (!window.confirm(message)) {
    return;
  }
  const suffix = action === 'provision' ? '/provision' : `/power/${action}`;
  try {
    await api(`/machines/${encodeURIComponent(id)}${suffix}?confirm=true`, 'POST');
    setNotice('');
    await refresh();
  } catch (err) {
    window.alert(err.message);
  }
}

async function completeChallenge(id) {
  if (!id) {
    return;
  }
  if (!window.confirm('Mark challenge complete (self-reported)?')) {
    return;
  }
  try {
    await api(`/challenges/${encodeURIComponent(id)}/complete`, 'POST');
    setNotice('');
    await refresh();
  } catch (err) {
    window.alert(err.message);
  }
}

function renderTopology() {
  const nodes = machines.slice(0, 12);
  const w = 680;
  const h = 300;
  const cx = 340;
  const cy = 135;

  const lines = nodes
    .map((m, idx) => {
      const angle = (idx * 2 * Math.PI) / Math.max(nodes.length, 1) - Math.PI / 2;
      const x = cx + Math.cos(angle) * 210;
      const y = cy + Math.sin(angle) * 95;
      return (
        `<line x1="${cx}" y1="${cy}" x2="${x}" y2="${y}" stroke="#287f85" stroke-width="2" stroke-dasharray="4 5"/>` +
        `<circle cx="${x}" cy="${y}" r="21" fill="#143c48" stroke="#45e9b3" stroke-width="2"/>` +
        `<text x="${x}" y="${y + 4}" text-anchor="middle" fill="#cffff0" font-size="14">▣</text>` +
        `<text x="${x}" y="${y + 35}" text-anchor="middle" fill="#c9e8f2" font-size="12">${esc(m.name).slice(0, 17)}</text>`
      );
    })
    .join('');

  $('topology').innerHTML =
    `<svg class="topology-svg" viewBox="0 0 ${w} ${h}" role="img" aria-label="Virtual machine topology map (${nodes.length} machines)">` +
    `<circle cx="${cx}" cy="${cy}" r="48" fill="#103e45" stroke="#6dffcb" stroke-width="3"/>` +
    `<text x="${cx}" y="${cy - 5}" fill="#9effd9" font-weight="700" font-size="16" text-anchor="middle">GENESIS</text>` +
    `<text x="${cx}" y="${cy + 16}" fill="#b8dde4" font-size="12" text-anchor="middle">CONTROL</text>` +
    `${lines}</svg>`;
}

async function refresh() {
  try {
    const [overview, labList, machineList, challengeList, eventList] = await Promise.all([
      api('/overview'),
      api('/labs'),
      api('/machines'),
      api('/challenges'),
      api('/events'),
    ]);
    labs = labList;
    machines = machineList;
    challenges = challengeList;

    setNotice('');
    $('labcount').textContent = overview.counts.labs;
    $('machinecount').textContent = overview.counts.machines;
    $('challengecount').textContent = overview.counts.challenges;

    const conn = $('connected');
    conn.textContent = overview.libvirt_connected ? 'ONLINE' : 'OFFLINE';
    conn.className = overview.libvirt_connected ? 'status-online' : 'status-offline';

    $('labs').innerHTML =
      labList
        .map(
          (lab) =>
            `<div class="item"><strong>${esc(lab.name)}</strong>` +
            `<p class="muted">${esc(lab.description) || 'No description'}</p>` +
            `<span class="badge">${machineList.filter((m) => m.lab_id === lab.id).length} virtual machines</span></div>`
        )
        .join('') || '<p class="muted">No labs yet. Create a workspace to begin.</p>';

    $('machines').innerHTML =
      machineList
        .map((m) => {
          const id = esc(m.id);
          const buttons =
            m.state === 'planned'
              ? `<button type="button" data-action="provision" data-id="${id}">Provision VM</button>`
              : m.state === 'defined'
                ? `<button type="button" data-action="start" data-id="${id}">Start</button>` +
                  `<button type="button" class="danger" data-action="shutdown" data-id="${id}">Graceful Shutdown</button>`
                : '<span class="muted">Provisioning in progress…</span>';
          return (
            `<div class="item"><strong>${esc(m.name)}</strong> ` +
            `<span class="badge">${esc(m.runtime_state || m.state)}</span>` +
            `<p class="muted">${Number(m.vcpus)} vCPU · ${Number(m.memory_mb)} MB RAM · ${Number(m.disk_gb)} GB disk</p>` +
            `<div class="actions">${buttons}</div></div>`
          );
        })
        .join('') || '<p class="muted">No virtual machines planned.</p>';

    $('challenges').innerHTML =
      challengeList
        .map((ch) => {
          const btn =
            ch.status !== 'completed'
              ? ` <button type="button" data-action="complete" data-id="${esc(ch.id)}">Mark Complete</button>`
              : '';
          return (
            `<div class="item"><strong>${esc(ch.title)}</strong>` +
            `<p class="muted">${esc(ch.description)}</p>` +
            `<span class="badge">${esc(ch.status)}</span>${btn}</div>`
          );
        })
        .join('') || '<p class="muted">Create a Linux troubleshooting challenge.</p>';

    $('events').innerHTML =
      eventList
        .map(
          (ev) =>
            `<div><time>${esc(new Date(ev.timestamp * 1000).toLocaleString())}</time>` +
            `<b>${esc(ev.action)}</b> — ${esc(ev.detail)}</div>`
        )
        .join('') || '<p class="muted">No activity recorded yet.</p>';

    renderTopology();
  } catch (err) {
    const conn = $('connected');
    conn.textContent = 'ERROR';
    conn.className = 'status-error';
    if (err.status === 401 || err.status === 403) {
      setNotice(`Authentication required: ${err.message}. Click "API Token" to set GENESIS_TOKEN.`);
    } else {
      setNotice(err.message || 'Unable to load lab state.');
    }
  }
}

document.addEventListener('DOMContentLoaded', () => {
  $('tokenBtn').addEventListener('click', setToken);
  $('newLabBtn').addEventListener('click', () => showModal('lab'));
  $('planMachineBtn').addEventListener('click', () => showModal('machine'));
  $('newChallengeBtn').addEventListener('click', () => showModal('challenge'));
  $('cancelModalBtn').addEventListener('click', () => $('modal').close());
  $('editor').addEventListener('submit', handleEditorSubmit);

  $('machines').addEventListener('click', (event) => {
    const btn = event.target.closest('button[data-action][data-id]');
    if (!btn) {
      return;
    }
    vmAction(btn.dataset.id, btn.dataset.action);
  });

  $('challenges').addEventListener('click', (event) => {
    const btn = event.target.closest('button[data-action="complete"][data-id]');
    if (!btn) {
      return;
    }
    completeChallenge(btn.dataset.id);
  });

  refresh();
  window.setInterval(refresh, 10000);
});
