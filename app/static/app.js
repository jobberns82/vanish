'use strict';
const $ = s => document.querySelector(s);
const el = (tag, props = {}, ...kids) => {
  const e = Object.assign(document.createElement(tag), props);
  e.append(...kids.filter(k => k !== null && k !== false));
  return e;
};
const store = {
  get: (k, d) => { try { return localStorage.getItem(k) ?? d; } catch { return d; } },
  set: (k, v) => { try { localStorage.setItem(k, v); } catch {} }
};
const ICONS = {
  auto: '<circle cx="12" cy="12" r="8"/><path d="M12 4a8 8 0 0 1 0 16z" fill="currentColor"/>',
  light: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M2 12h2M20 12h2M5 5l1.5 1.5M17.5 17.5 19 19M19 5l-1.5 1.5M6.5 17.5 5 19"/>',
  dark: '<path d="M20 14.5A8.5 8.5 0 0 1 9.5 4 8.5 8.5 0 1 0 20 14.5z"/>',
  out: '<path d="M10 4H5v16h5M15 8l4 4-4 4M19 12H9"/>',
  zoom: '<circle cx="11" cy="11" r="6"/><path d="m20 20-4.5-4.5M11 8v6M8 11h6"/>',
  close: '<path d="M6 6l12 12M18 6 6 18"/>',
  check: '<path d="m5 12 5 5 9-10"/>',
  left: '<path d="M4 9h11a5 5 0 0 1 0 10h-3M4 9l4-4M4 9l4 4"/>',
  right: '<path d="M20 9H9a5 5 0 0 0 0 10h3M20 9l-4-4M20 9l-4 4"/>'
};
const icon = name => {
  const s = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  s.setAttribute('viewBox', '0 0 24 24');
  s.innerHTML = ICONS[name];
  return s;
};

/* thema */
const media = matchMedia('(prefers-color-scheme: dark)');
function applyTheme() {
  const t = store.get('theme', 'auto');
  document.documentElement.dataset.theme = t === 'auto' ? (media.matches ? 'dark' : 'light') : t;
  document.querySelectorAll('.theme button').forEach(b => b.classList.toggle('on', b.dataset.t === t));
}
document.querySelectorAll('.theme').forEach(box => {
  for (const [t, label] of [['auto', 'Automatisch'], ['light', 'Licht'], ['dark', 'Donker']]) {
    const b = el('button', { type: 'button', title: label, onclick: () => { store.set('theme', t); applyTheme(); } });
    b.dataset.t = t;
    b.append(t === 'auto' ? 'Auto' : icon(t));
    box.append(b);
  }
});
media.onchange = applyTheme;
applyTheme();

/* server */
async function api(path, body) {
  const r = await fetch('/api/' + path, body === undefined ? {} : {
    method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Vanish': '1' }, body: JSON.stringify(body)
  });
  const j = await r.json().catch(() => ({}));
  if (r.status === 401 && path !== 'login') { location.reload(); }
  if (!r.ok) throw new Error(j.error || 'Er ging iets mis');
  return j;
}

let data = { items: [], groups: { exact: [], similar: [] }, trash: [] };
let byId = new Map();
let tab = 'bad';
let selected = new Set();
let order = [];          // volgorde op het scherm, voor de viewer en shift-klik
let lastClick = null;
let running = false;

const TABS = [['bad', 'Kapot'], ['doubt', 'Twijfel'], ['exact', 'Duplicaten'], ['similar', 'Gelijkend'],
  ['small', 'Lage resolutie'], ['blur', 'Onscherp'], ['all', 'Alles'], ['rename', 'Hernoemen'], ['trash', 'Prullenbak']];

const longEdge = i => Math.max(i.w, i.h);
const limit = () => Number(store.get('edge', 800));
const blurLimit = () => Number(store.get('blur', 60));
const bytes = n => n > 1e9 ? (n / 1e9).toFixed(1) + ' GB' : n > 1e6 ? (n / 1e6).toFixed(1) + ' MB' : Math.ceil(n / 1e3) + ' kB';
const base = p => p.slice(p.lastIndexOf('/') + 1);
const date = t => new Date(t * 1000).toLocaleDateString('nl-NL', { day: 'numeric', month: 'short', year: 'numeric' });

function list(name) {
  const it = data.items;
  switch (name) {
    case 'bad': return it.filter(i => i.status === 2);
    case 'doubt': return it.filter(i => i.status === 1);
    case 'small': return it.filter(i => i.status < 2 && i.w && longEdge(i) < limit()).sort((a, b) => longEdge(a) - longEdge(b));
    case 'blur': return it.filter(i => i.status < 2 && i.sharp !== null && i.sharp < blurLimit()).sort((a, b) => a.sharp - b.sharp);
    default: return it;
  }
}
const count = name => name === 'rename' ? '' : name === 'trash' ? data.trash.length
  : data.groups[name] ? data.groups[name].length : list(name).length;

async function load() {
  data = await api('data');
  byId = new Map(data.items.map(i => [i.id, i]));
  const known = new Set((tab === 'trash' ? data.trash : data.items).map(i => i.id));
  selected = new Set([...selected].filter(id => known.has(id)));
  render();
}

function tile(i, keep) {
  const pic = el('div', { className: 'pic' });
  const img = i.thumb ? el('img', { loading: 'lazy', alt: '', src: `/api/thumb/${i.id}?v=${i.v}` }) : el('span', {}, 'Geen beeld');
  const zoom = el('button', { className: 'icon zoom', title: 'Bekijken', onclick: e => { e.stopPropagation(); view(i.id); } }, icon('zoom'));
  pic.append(img, zoom, i.kind === 'raw' ? el('span', { className: 'tag' }, i.pair.length ? 'RAW+JPEG' : 'RAW') : '');
  let text = `${i.w ? i.w + ' × ' + i.h + ' · ' : ''}${bytes(i.size)}`, cls = 'sub';
  if (i.status && (tab === 'bad' || tab === 'doubt' || tab === 'all')) {
    text = (i.preview ? 'JPEG te redden · ' : '') + i.reasons.join(', ');
    cls += i.status === 2 ? ' bad' : ' warn';
  }
  const t = el('div', { className: 'tile' + (selected.has(i.id) ? ' sel' : ''), title: i.path + '\n' + i.reasons.join('\n') },
    el('span', { className: 'check' }, icon('check')), pic,
    el('div', { className: 'name' }, keep ? el('span', { className: 'keep' }, 'Houden · ') : '', base(i.path)),
    el('div', { className: cls }, text));
  t.dataset.id = i.id;
  t.onclick = e => toggle(i.id, e.shiftKey);
  t.ondblclick = () => view(i.id);
  return t;
}

function toggle(id, range) {
  const on = !selected.has(id);
  let ids = [id];
  if (range && lastClick !== null) {
    const a = order.indexOf(lastClick), b = order.indexOf(id);
    if (a >= 0 && b >= 0) ids = order.slice(Math.min(a, b), Math.max(a, b) + 1);
  }
  ids.forEach(x => on ? selected.add(x) : selected.delete(x));
  lastClick = id;
  mark();
}
function mark() {
  document.querySelectorAll('[data-id]').forEach(e => e.classList.toggle('sel', selected.has(Number(e.dataset.id))));
  renderBar();
}

function slider(label, key, min, max, step, fallback, show) {
  const out = el('b', {}, show(Number(store.get(key, fallback))));
  const r = el('input', { type: 'range', min, max, step, value: store.get(key, fallback), ariaLabel: label });
  r.oninput = () => { store.set(key, r.value); out.textContent = show(Number(r.value)); };
  r.onchange = () => { selected.clear(); render(); };
  return [el('span', {}, label), r, out];
}

/* Grote lijsten in stukken tekenen terwijl je scrolt: alles blijft op een pagina. */
let watcher, drawn = 0, drawnFor = '';
function fill(box, things, make, step) {
  let next = 0;
  const end = el(box.tagName === 'TBODY' ? 'tr' : 'div', { className: 'more' });
  const add = upto => {
    end.before(...things.slice(next, upto).map(make));
    next = Math.min(upto, things.length);
    drawn = next;
    if (next >= things.length) { watcher.disconnect(); end.remove(); }
  };
  box.append(end);
  watcher = new IntersectionObserver(seen => {
    if (!seen[0].isIntersecting) return;
    add(next + step);
    if (end.isConnected) { watcher.unobserve(end); watcher.observe(end); }
  }, { rootMargin: '1200px' });
  // na verwijderen of draaien op dezelfde plek blijven
  add(Math.max(step, drawnFor === tab ? drawn : 0));
  drawnFor = tab;
  if (end.isConnected) watcher.observe(end);
}

function render() {
  watcher?.disconnect();
  $('#tabs').replaceChildren(...TABS.map(([k, label]) => el('button', {
    className: k === tab ? 'on' : '',
    onclick: () => { tab = k; renameIds = []; selected.clear(); lastClick = null; render(); }
  }, label, el('b', {}, String(count(k))))));
  renderId++;

  const tools = $('#tools'), content = $('#content');
  tools.replaceChildren();
  content.replaceChildren();
  order = [];

  if (data.groups[tab]) return renderGroups(data.groups[tab]);
  if (tab === 'trash') return renderTrash();
  if (tab === 'rename') { renderBar(); return renderRename(); }

  const items = list(tab);
  order = items.map(i => i.id);
  if (tab === 'small') {
    const n = el('input', { type: 'number', min: 1, step: 100, value: limit(), ariaLabel: 'Lange rand in pixels' });
    n.onchange = () => { if (Number(n.value) > 0) store.set('edge', Math.round(n.value)); selected.clear(); render(); };
    tools.append(el('span', {}, 'Lange rand kleiner dan'), n, el('span', {}, 'px'));
  }
  if (tab === 'blur') tools.append(...slider('Gevoeligheid', 'blur', 5, 400, 5, 60, v => String(v)));
  if (items.length) {
    tools.append(el('span', { className: 'grow' }),
      el('span', {}, `${items.length} ${items.length === 1 ? 'foto' : 'foto\'s'} · ${bytes(items.reduce((s, i) => s + i.size, 0))}`),
      el('button', { onclick: () => { order.forEach(id => selected.add(id)); mark(); } }, 'Alles selecteren'));
    const grid = el('div', { className: 'card grid' });
    content.append(grid);
    fill(grid, items, i => tile(i), 200);
  } else {
    empty(data.items.length ? 'Niets gevonden' : 'Nog geen scan. Kies Scannen en selecteer een map.');
  }
  renderBar();
}
const empty = text => $('#content').append(el('div', { className: 'card empty' }, text));

function renderGroups(groups) {
  if (groups.length) {
    const card = el('div', { className: 'card' });
    order = groups.flat();
    $('#tools').append(el('span', {}, `${groups.length} ${groups.length === 1 ? 'groep' : 'groepen'}`), el('span', { className: 'grow' }),
      el('button', { onclick: () => { selected = new Set(groups.flatMap(g => g.slice(1))); mark(); } }, 'Selecteer alles behalve Houden'));
    $('#content').append(card);
    fill(card, groups, g => {
      const items = g.map(id => byId.get(id)).filter(Boolean);
      return el('section', { className: 'group' },
        el('header', {}, `${items.length} ${tab === 'exact' ? 'identieke' : 'gelijkende'} foto's · ${date(items[0].taken)}`),
        el('div', { className: 'grid' }, ...items.map((i, n) => tile(i, n === 0))));
    }, 50);
  } else empty('Niets gevonden');
  renderBar();
}

function renderTrash() {
  order = data.trash.map(t => t.id);
  if (!data.trash.length) { empty('De prullenbak is leeg'); return renderBar(); }
  $('#tools').append(el('span', {}, `${data.trash.length} bestanden · ${bytes(data.trash.reduce((s, t) => s + t.size, 0))}`),
    el('span', { className: 'grow' }),
    el('button', { onclick: () => { order.forEach(id => selected.add(id)); mark(); } }, 'Alles selecteren'));
  const body = el('tbody');
  $('#content').append(el('div', { className: 'card' }, el('table', {}, body)));
  fill(body, data.trash, t => {
    const tr = el('tr', { className: selected.has(t.id) ? 'sel' : '', onclick: e => toggle(t.id, e.shiftKey) },
      el('td', {}, t.path), el('td', {}, bytes(t.size)), el('td', {}, date(t.deleted)));
    tr.dataset.id = t.id;
    return tr;
  }, 300);
  renderBar();
}

/* hernoemen */
let renderId = 0;
let renameIds = [];      // leeg = de hele collectie
async function renderRename() {
  const mine = renderId;
  const months = store.get('months', '0') === '1';
  const p = await api('plan', { ids: renameIds, months });
  if (mine !== renderId) return;
  const total = p.groups.reduce((n, g) => n + g.length, 0);
  const c = el('input', { type: 'checkbox', checked: months, onchange: () => { store.set('months', c.checked ? '1' : '0'); render(); } });
  $('#tools').replaceChildren(el('label', {}, c, ' Mappen per jaar en maand'),
    ...(renameIds.length ? [el('button', { onclick: () => { renameIds = []; render(); } }, 'Toon alle foto\'s')] : []),
    el('span', { className: 'grow' }),
    el('span', {}, `${total} bestanden`),
    ...(p.undo ? [el('button', { onclick: async () => {
      if (await ask(`De laatste keer hernoemen (${p.undo} bestanden) ongedaan maken?`, 'Ongedaan maken')) await action('undo', {});
    } }, 'Ongedaan maken')] : []),
    el('button', { className: 'primary', disabled: !total || running, onclick: async () => {
      if (await ask(`${total} bestanden hernoemen?`, 'Hernoemen')) await action('rename', { ids: renameIds, months });
    } }, 'Hernoemen'));
  const notes = [p.stale && `${p.stale} foto's eerst opnieuw scannen.`,
    p.unchanged && `${p.unchanged} hebben al de juiste naam.`,
    p.undated.length && `${p.undated.length} zonder opnamedatum blijven ongewijzigd.`].filter(Boolean);
  const content = $('#content');
  content.replaceChildren();
  if (notes.length) content.append(el('p', { className: 'note', title: p.undated.slice(0, 40).join('\n') }, notes.join(' ')));
  if (!total) return empty('Niets te hernoemen');
  const body = el('tbody');
  content.append(el('div', { className: 'card' }, el('table', { className: 'plan' }, body)));
  fill(body, p.groups.flat(), ([a, b]) => el('tr', {}, el('td', {}, a), el('td', {}, '→ ' + b)), 300);
}

function turn(ids, turns) {
  // RAW en JPEG van dezelfde opname alleen samen draaien als dat is aangevinkt
  const all = withPair ? [...new Set(ids.flatMap(id => [id, ...(byId.get(id)?.pair ?? [])]))] : ids;
  return action('rotate', { ids: all, turns });
}
const turnButtons = fn => [['left', 3, 'Linksom draaien'], ['right', 1, 'Rechtsom draaien']]
  .map(([name, turns, title]) => el('button', { className: 'icon', title, ariaLabel: title, onclick: () => fn(turns) }, icon(name)));

function ask(text, yes) {
  $('#asktext').textContent = text;
  $('#yes').textContent = yes;
  $('#ask').returnValue = '';
  $('#ask').showModal();
  return new Promise(done => $('#ask').onclose = () => done($('#ask').returnValue === 'yes'));
}
$('#yes').onclick = () => $('#ask').close('yes');
$('#no').onclick = () => $('#ask').close();

const nl = n => n.toLocaleString('nl-NL');
const sleep = ms => new Promise(done => setTimeout(done, ms));
let busy = false, hideTimer;

function showJob(job, finished) {
  const box = $('#job');
  clearTimeout(hideTimer);
  box.hidden = false;
  $('#jlabel').textContent = finished ? `${job.label}: klaar` : job.label;
  $('#jcount').textContent = job.total ? `${nl(job.done)} van ${nl(job.total)} (${Math.floor(job.done / job.total * 100)}%)` : 'Voorbereiden';
  const bar = $('#jbar');
  if (job.total) { bar.max = job.total; bar.value = job.done; }
  else bar.removeAttribute('value');
}

// volgt een actie op de server tot die klaar is, ook na het verversen van de pagina
async function follow(id) {
  busy = true;
  renderBar();
  const started = Date.now();
  let job, shown = false;
  for (;;) {
    try { job = (await api('status')).job; } catch { await sleep(1500); continue; }
    if (job.id !== id || !job.running) break;
    if (Date.now() - started > 400) { shown = true; showJob(job); }
    await sleep(400);
  }
  if (shown) $('#jlabel').textContent = `${job.label}: overzicht bijwerken`;
  await load();
  busy = false;
  renderBar();
  if (shown) {
    showJob(job, true);
    hideTimer = setTimeout(() => $('#job').hidden = true, 2500);
  }
  const failed = job.result?.failed;
  if (failed?.length) await ask(`Niet gelukt (${failed.length}):\n` + failed.slice(0, 8).join('\n'), 'Sluiten');
}

async function action(path, body) {
  try {
    const { job } = await api(path, body);
    await follow(job);
  } catch (e) {
    await ask(e.message, 'Sluiten');
    await load();
  }
}

let withPair = false;
async function toTrash(ids) {
  // bij een groep nooit ongemerkt alle exemplaren weggooien
  if (data.groups[tab]) {
    const chosen = new Set(ids);
    const all = data.groups[tab].filter(g => g.every(id => chosen.has(id))).length;
    if (all && !await ask(`Van ${all} groep(en) is elk exemplaar geselecteerd. Er blijft dan niets van over. Toch doorgaan?`, 'Doorgaan')) return;
  }
  if (busy) return;
  ids.forEach(id => selected.delete(id));
  await action('trash', { ids, pair: withPair });
}

function renderBar() {
  const bar = $('#bar'), ids = [...selected];
  bar.hidden = busy || !ids.length;
  bar.replaceChildren();
  if (!ids.length) { withPair = false; return; }
  const b = (text, fn, cls = '') => el('button', { className: cls, onclick: fn }, text);
  bar.append(el('span', {}, `${ids.length} geselecteerd`));
  if (tab === 'trash') {
    bar.append(b('Terugzetten', () => action('restore', { ids }), 'primary'),
      b('Definitief wissen', async () => {
        if (await ask(`${ids.length} bestand(en) definitief wissen? Dit kan niet ongedaan worden gemaakt.`, 'Wissen'))
          await action('purge', { ids });
      }));
  } else {
    const items = ids.map(id => byId.get(id)).filter(Boolean);
    if (items.some(i => i.pair.length)) {
      const c = el('input', { type: 'checkbox', checked: withPair, onchange: () => withPair = c.checked });
      bar.append(el('label', {}, c, 'Ook RAW/JPEG-partner'));
    }
    bar.append(b('Naar prullenbak', () => toTrash(ids), 'primary'), ...turnButtons(t => turn(ids, t)),
      b('Hernoemen', () => { renameIds = ids; selected.clear(); tab = 'rename'; render(); }));
    const rescue = items.filter(i => i.preview).map(i => i.id);
    if (rescue.length) bar.append(b(`JPEG redden (${rescue.length})`, () => { selected.clear(); action('extract', { ids: rescue }); }));
    if (items.some(i => i.status)) bar.append(b('Is goed', () => { selected.clear(); action('approve', { ids, value: true }); }));
    if (items.some(i => i.approved)) bar.append(b('Opnieuw beoordelen', () => { selected.clear(); action('approve', { ids, value: false }); }));
  }
  bar.append(el('button', { className: 'icon', title: 'Selectie wissen', onclick: () => { selected.clear(); mark(); } }, icon('close')));
}

/* viewer */
let current = null;
function view(id) {
  const i = byId.get(id);
  if (!i) return;
  current = id;
  $('#vname').textContent = i.path;
  $('#vmeta').textContent = [i.w ? `${i.w} × ${i.h}` : '', bytes(i.size), date(i.taken), ...i.reasons].filter(Boolean).join(' · ');
  $('#vimg').src = `/api/view/${id}?v=${i.v}`;
  const b = (text, fn, cls = '') => el('button', { className: cls, onclick: fn }, text);
  $('#vfoot').replaceChildren(
    b('‹ Vorige', () => step(-1)),
    b('Naar prullenbak (Del)', () => viewerTrash(id), 'primary'),
    ...turnButtons(t => viewerTurn(t)),
    ...(i.status ? [b('Is goed (G)', () => viewerApprove(id))] : []),
    ...(i.preview ? [b('JPEG redden', async () => { $('#viewer').close(); await action('extract', { ids: [id] }); })] : []),
    b(selected.has(id) ? 'Deselecteren' : 'Selecteren', () => { toggle(id); view(id); }),
    b('Volgende ›', () => step(1)));
  if (!$('#viewer').open) $('#viewer').showModal();
}
function step(d) {
  const n = order.indexOf(current) + d;
  if (n >= 0 && n < order.length) view(order[n]);
}
async function advance(job) {
  const at = order.indexOf(current), after = order.slice(at + 1).concat(order.slice(0, at).reverse());
  await job();
  const next = after.find(id => order.includes(id) && byId.has(id));
  next !== undefined ? view(next) : $('#viewer').close();
}
const viewerTrash = id => advance(async () => {
  selected.delete(id);
  await action('trash', { ids: [id], pair: false });
});
async function viewerTurn(turns) {
  const id = current;
  await turn([id], turns);
  view(id);
}
const viewerApprove = id => advance(() => action('approve', { ids: [id], value: true }));
$('#vclose').append(icon('close'));
$('#vclose').onclick = () => $('#viewer').close();
document.addEventListener('keydown', e => {
  if (!$('#viewer').open || e.repeat) return;
  if (e.key === 'ArrowLeft') step(-1);
  else if (e.key === 'ArrowRight') step(1);
  else if (e.key === 'Delete' || e.key === 'Backspace') { e.preventDefault(); viewerTrash(current); }
  else if (e.key === 'r') viewerTurn(1);
  else if (e.key === 'g' && byId.get(current)?.status) viewerApprove(current);
});

/* map kiezen en scannen */
let folder = '';
async function browse(path) {
  folder = path;
  const { folders } = await api('folders?path=' + encodeURIComponent(path));
  const parts = path ? path.split('/') : [];
  $('#crumb').textContent = '/photos' + (path ? '/' + path : '');
  const li = (text, to) => el('li', { onclick: () => browse(to) }, text);
  $('#dirs').replaceChildren(
    ...(parts.length ? [li('‹ Terug', parts.slice(0, -1).join('/'))] : []),
    ...folders.map(f => li(f, path ? path + '/' + f : f)));
}
$('#scan').onclick = async () => {
  const last = (await api('folder')).folder;
  try { await browse(last); } catch { await browse(''); }
  $('#picker').showModal();
};
$('#pcancel').onclick = () => $('#picker').close();
$('#pstart').onclick = async () => { $('#picker').close(); await api('scan', { folder }); running = true; poll(); };
$('#cancel').onclick = () => api('cancel', {});

let timer, lastLoad = 0;
async function poll() {
  clearTimeout(timer);
  const s = await api('status');
  $('#progress').hidden = !s.running;
  $('#scan').disabled = s.running;
  if (s.running) {
    $('#ptext').textContent = s.total ? `${s.done} van ${s.total} onderzocht` : 'Foto\'s zoeken';
    $('#pbar').max = s.total || 1;
    $('#pbar').value = s.done;
    $('#pfile').textContent = s.current;
    // tussentijds tonen, maar niet verversen tijdens selecteren of bekijken
    if (Date.now() - lastLoad > Math.max(10000, data.items.length * 3) && !selected.size && !document.querySelector('dialog[open]')) {
      lastLoad = Date.now();
      await load();
    }
    timer = setTimeout(poll, 1000);
  } else if (running) {
    await load();
    const notes = [s.error && 'Scan gestopt: ' + s.error, s.skipped && `${s.skipped} bestand(en) overgeslagen: niet te openen of ongeldige naam.`].filter(Boolean);
    if (notes.length) ask(notes.join(' '), 'Sluiten');
  }
  running = s.running;
}

/* inloggen */
$('#logout').append(icon('out'));
$('#logout').onclick = async () => { await api('logout', {}); location.reload(); };
(async () => {
  const me = await api('me');
  document.querySelectorAll('.ver').forEach(e => e.textContent = 'v' + me.version);
  if (me.user) {
    $('#app').hidden = false;
    await load();
    poll();
    const { job } = await api('status');
    if (job.running) follow(job.id);
    return;
  }
  $('#login').hidden = false;
  if (me.setup) {
    $('#loginbtn').textContent = 'Account aanmaken';
    $('#pass').placeholder = 'Wachtwoord (minimaal 8 tekens)';
    $('#pass').autocomplete = 'new-password';
    $('#pass2').hidden = false;
    $('#pass2').required = true;
  }
  $('#login form').onsubmit = async e => {
    e.preventDefault();
    if (me.setup && $('#pass').value !== $('#pass2').value) {
      $('#loginerr').textContent = 'Wachtwoorden zijn niet gelijk';
      return;
    }
    try {
      await api(me.setup ? 'setup' : 'login', { user: $('#user').value, password: $('#pass').value });
      location.reload();
    } catch (err) { $('#loginerr').textContent = err.message; }
  };
})();
