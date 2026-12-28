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

let data = { items: [], groups: { exact: [], similar: [] }, folders: {}, trash: [] };
let byId = new Map();
let trashById = new Map();
const find = id => (tab === 'trash' ? trashById : byId).get(id);
let tab = 'bad';
let selected = new Set();
let order = [];          // volgorde op het scherm, voor de viewer en shift-klik
let lastClick = null;
let running = false;

const TABS = [['bad', 'Kapot'], ['doubt', 'Twijfel'], ['exact', 'Duplicaten'], ['similar', 'Gelijkend'], ['compare', 'Vergelijken'],
  ['small', 'Lage resolutie'], ['blur', 'Onscherp'], ['graphic', 'Geen foto'], ['all', 'Alles'], ['sort', 'Sorteren'], ['rename', 'Hernoemen'], ['trash', 'Prullenbak']];

const longEdge = i => Math.max(i.w, i.h);
const limit = () => Number(store.get('edge', 800));
const blurLimit = () => Number(store.get('blur', 60));
const damageLimit = () => Number(store.get('damage', 0));
const byDate = () => store.get('order', 'map') === 'date';
const SORTABLE = ['bad', 'doubt', 'all', 'graphic'];
const BY_KIND = ['bad', 'doubt', 'all'];
let kindOnly = '';         // '', 'jpeg' of 'raw'
let showLight = false;   // in Kapot: juist de lichter beschadigde tonen
// Alleen grijze en uitgesmeerde vlakken zijn te meten; bij elke andere vorm van schade is het aandeel onbekend (null).
function damage(i) {
  if (i.reasons.includes('Plotselinge kleurverschuiving')) return null;
  const found = i.reasons.map(r => /(?:vlak onderaan|vlakken|grijs vlak|strook onderaan) \((\d+)%\)/.exec(r)).filter(Boolean);
  return found.length ? Math.max(...found.map(m => Number(m[1]))) : null;
}
const light = i => damage(i) !== null && damage(i) < damageLimit();
const bytes = n => n > 1e9 ? (n / 1e9).toFixed(1) + ' GB' : n > 1e6 ? (n / 1e6).toFixed(1) + ' MB' : Math.ceil(n / 1e3) + ' kB';
const base = p => p.slice(p.lastIndexOf('/') + 1);
const date = t => new Date(t * 1000).toLocaleDateString('nl-NL', { day: 'numeric', month: 'short', year: 'numeric' });

const inFolder = (i, f) => f !== undefined && (f === '' || i.path.startsWith(f + '/'));
function list(name) {
  const it = data.items.filter(i => inFolder(i, data.folders[name]));
  switch (name) {
    case 'bad': return it.filter(i => i.status === 2);
    case 'doubt': return it.filter(i => i.status === 1);
    case 'small': return it.filter(i => i.status < 2 && i.w && longEdge(i) < limit()).sort((a, b) => longEdge(a) - longEdge(b));
    case 'blur': return it.filter(i => i.status < 2 && i.sharp !== null && i.sharp < blurLimit()).sort((a, b) => a.sharp - b.sharp);
    case 'graphic': return it.filter(i => i.graphic);
    default: return it;
  }
}
const count = name => name === 'rename' || name === 'sort' || name === 'compare' ? '' : name === 'trash' ? data.trash.length
  : data.folders[name] === undefined ? ''
  : name === 'exact' || name === 'similar' ? data.groups[name]?.length ?? '' : list(name).length;

let plans = {};            // voorstellen blijven staan tot er iets verandert
let freshGroups = {};      // voor welke tabbladen de groepen actueel zijn

async function load() {
  data = await api('data');
  plans = {};
  freshGroups = {};
  byId = new Map(data.items.map(i => [i.id, i]));
  trashById = new Map(data.trash.map(i => [i.id, i]));
  for (const t of ['exact', 'similar']) if (data.groups[t]) data.groups[t] = present(data.groups[t]);
  const known = new Set((tab === 'trash' ? data.trash : data.items).map(i => i.id));
  selected = new Set([...selected].filter(id => known.has(id)));
  render();
}

// van een eerder berekende groep alleen wat er nog is
const present = groups => groups.map(g => g.filter(id => byId.has(id))).filter(g => g.length > 1);

async function refreshGroups(name) {
  if (freshGroups[name] || data.folders[name] === undefined) return;
  freshGroups[name] = 'bezig';
  const mine = freshGroups;
  const found = present((await api('groups?tab=' + name)).groups);
  if (mine !== freshGroups) return;       // intussen opnieuw geladen
  mine[name] = true;
  const changed = JSON.stringify(found) !== JSON.stringify(data.groups[name]);
  data.groups[name] = found;
  if (changed && tab === name) render();
}

const working = text => $('#content').append(el('div', { className: 'card empty working' }, text));

function tile(i, keep) {
  const pic = el('div', { className: 'pic' });
  const img = i.thumb ? el('img', { loading: 'lazy', alt: '', src: tab === 'trash' ? `/api/trash-thumb/${i.id}` : `/api/thumb/${i.id}?v=${i.v}` }) : el('span', {}, 'Geen beeld');
  const zoom = el('button', { className: 'icon zoom', title: 'Bekijken', onclick: e => { e.stopPropagation(); view(i.id); } }, icon('zoom'));
  pic.append(img, zoom, i.kind === 'raw' ? el('span', { className: 'tag' }, i.pair.length ? 'RAW+JPEG' : 'RAW') : '');
  let text = `${i.w ? i.w + ' × ' + i.h + ' · ' : ''}${bytes(i.size)}`, cls = 'sub';
  if (i.status && (tab === 'bad' || tab === 'doubt' || tab === 'all' || tab === 'trash')) {
    text = (i.preview ? 'JPEG te redden · ' : '') + i.reasons.join(', ');
    cls += i.status === 2 ? ' bad' : ' warn';
  }
  if (tab === 'graphic') text = i.graphic + ' · ' + text;
  const t = el('div', { className: 'tile' + (selected.has(i.id) ? ' sel' : ''), title: i.path + '\n' + i.reasons.join('\n') },
    el('span', { className: 'check' }, icon('check')), pic,
    el('div', { className: 'name' }, keep ? el('span', { className: 'keep' }, 'Houden · ') : '', base(i.path)),
    el('div', { className: cls }, text),
    tab === 'trash' && i.copy && i.copy !== '-' ? el('div', { className: 'sub also', title: '/' + i.copy }, 'Staat ook in /' + i.copy) : '',
    byDate() && (SORTABLE.includes(tab) || tab === 'trash') ? el('div', { className: 'sub' }, i.dated ? date(i.taken) : 'geen opnamedatum') : '');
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

  renderWhere();
  const tools = $('#tools'), content = $('#content');
  tools.replaceChildren();
  content.replaceChildren();
  order = [];

  const scanned = data.folders[tab] !== undefined;
  if (!scanned && tab !== 'trash' && tab !== 'compare' && !(tab === 'rename' && renameIds.length)) {
    empty('Kies een map om te scannen.');
    return renderBar();
  }
  if (tab === 'exact' || tab === 'similar') {
    refreshGroups(tab);
    if (data.groups[tab]) return renderGroups(data.groups[tab]);
    renderBar();
    return working('Bezig met zoeken…');
  }
  if (tab === 'trash') return renderTrash();
  if (tab === 'rename') { renderBar(); return renderRename(); }
  if (tab === 'sort') { renderBar(); return renderSort(); }
  if (tab === 'compare') { renderBar(); return renderCompare(); }
  if (tab === 'graphic' && data.unread) {
    renderBar();
    if (!busy && !running) return action('read', {});
  }

  let items = list(tab), lighter = 0;
  if (BY_KIND.includes(tab) && (kindOnly || items.some(i => i.kind === 'raw'))) {
    if (kindOnly) items = items.filter(i => i.kind === kindOnly);
    // bij wisselen vervalt de selectie, zodat er niets ongezien meegaat
    const sw = (text, value) => el('button', { className: kindOnly === value ? 'on' : '',
      onclick: () => { kindOnly = value; selected.clear(); lastClick = null; drawnFor = ''; render(); } }, text);
    tools.append(el('div', { className: 'switch' }, sw('Alles', ''), sw('JPG', 'jpeg'), sw('RAW', 'raw')));
  }
  if (tab === 'bad') {
    const found = items.filter(light);
    lighter = found.length;
    if (!lighter) showLight = false;
    items = showLight ? found : items.filter(i => !light(i));
    if (found.length || items.some(i => damage(i) !== null)) {
      tools.append(...slider('Schade vanaf', 'damage', 0, 100, 1, 0, v => v + '%'));
      if (lighter) tools.append(el('button', { onclick: () => { showLight = !showLight; selected.clear(); render(); } },
        showLight ? 'Terug naar zwaarder' : `Toon ${lighter} lichter`));
    }
  }
  tools.append(...undoButton(data.moved));
  if (SORTABLE.includes(tab)) {
    if (byDate()) items = [...items].sort((a, b) => b.dated - a.dated || a.taken - b.taken);
    const sw = (text, value) => el('button', { className: byDate() === (value === 'date') ? 'on' : '',
      onclick: () => { store.set('order', value); drawnFor = ''; render(); } }, text);
    tools.append(el('div', { className: 'switch' }, sw('Op map', 'map'), sw('Op datum', 'date')));
  }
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
    empty('Niets gevonden');
  }
  renderBar();
}
const empty = text => $('#content').append(el('div', { className: 'card empty' }, text));

function renderWhere() {
  const box = $('#where'), f = data.folders[tab];
  box.hidden = tab === 'trash' || tab === 'compare';
  if (box.hidden) return;
  box.replaceChildren(el('span', {}, f === undefined ? 'Nog niet gescand' : '/' + f),
    el('button', { className: f === undefined ? 'primary' : '', disabled: scanning, onclick: () => scanTab(tab) },
      f === undefined ? 'Kies map en scan' : 'Andere map of opnieuw'));
}
const scanTab = name => pick(data.folders[name] || '', 'Deze map scannen', async path => {
  try { await api('scan', { folder: path, tab: name }); } catch (e) { return ask(e.message, 'Sluiten'); }
  selected.clear();
  running = true;
  await load();
  poll();
});

function renderGroups(groups) {
  $('#tools').append(...undoButton(data.moved));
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

function chooseTrash() {
  pick(data.trash_dir || '', 'Hier de prullenbak', async path => {
    const name = $('#pnew').value.trim(), where = '/' + [path, name].filter(Boolean).join('/');
    if (data.trash.length && !await ask(`${nl(data.trash.length)} bestanden in de prullenbak verhuizen mee naar ${where}.`, 'Verhuizen')) return;
    await action('trash-folder', { folder: path, name });
  }, true, 'Kies een lege map of typ een nieuwe naam.');
}

let trashView = 'all';     // all, alone (geen ander exemplaar) of copied
let trashFilter = 'all';   // dezelfde indeling als de tabbladen
const TRASH_FILTERS = [['all', 'Alles', () => true], ['bad', 'Kapot', i => i.status === 2], ['doubt', 'Twijfel', i => i.status === 1],
  ['small', 'Lage resolutie', i => i.status < 2 && i.w && longEdge(i) < limit()],
  ['blur', 'Onscherp', i => i.status < 2 && i.sharp !== null && i.sharp < blurLimit()], ['graphic', 'Geen foto', i => i.graphic]];

function renderTrash() {
  const tools = $('#tools'), content = $('#content');
  content.append(el('p', { className: 'note' },
    data.trash_dir ? `Map: /${data.trash_dir} ` : 'Map: verborgen (.vanish-trash op dezelfde schijf) ',
    el('button', { onclick: chooseTrash }, 'Kies map')));
  if (!data.trash.length) { empty('De prullenbak is leeg'); return renderBar(); }

  // bij wisselen vervalt de selectie, zodat er niets ongezien meegaat
  const change = set => () => { set(); selected.clear(); lastClick = null; drawnFor = ''; render(); };
  const sw = (on, text, set, off) => el('button', { className: on ? 'on' : '', disabled: !!off, onclick: change(set) }, text);
  const group = (...buttons) => el('div', { className: 'switch' }, ...buttons);

  const alone = data.trash.filter(t => t.copy === ''), copied = data.trash.filter(t => t.copy && t.copy !== '-');
  const unchecked = data.trash.filter(t => t.copy === null).length, checked = alone.length + copied.length > 0;
  if (!checked) trashView = 'all';
  let items = trashView === 'alone' ? alone : trashView === 'copied' ? copied : data.trash;
  if (checked) tools.append(group(sw(trashView === 'all', 'Alles', () => { trashView = 'all'; }),
    sw(trashView === 'alone', `Geen ander exemplaar ${nl(alone.length)}`, () => { trashView = 'alone'; }),
    sw(trashView === 'copied', `Staat er nog ${nl(copied.length)}`, () => { trashView = 'copied'; })));

  tools.append(group(...TRASH_FILTERS.map(([key, label, test]) => {
    const n = items.filter(test).length;
    return sw(trashFilter === key, `${label} ${nl(n)}`, () => { trashFilter = key; showLight = false; }, !n && trashFilter !== key);
  })));
  items = items.filter(TRASH_FILTERS.find(f => f[0] === trashFilter)[2]);

  if (kindOnly || items.some(i => i.kind === 'raw')) {
    if (kindOnly) items = items.filter(i => i.kind === kindOnly);
    tools.append(group(...[['Alles', ''], ['JPG', 'jpeg'], ['RAW', 'raw']].map(([text, value]) =>
      sw(kindOnly === value, text, () => { kindOnly = value; }))));
  }
  if (trashFilter === 'bad') {
    const found = items.filter(light);
    if (!found.length) showLight = false;
    items = showLight ? found : items.filter(i => !light(i));
    if (found.length || items.some(i => damage(i) !== null)) {
      tools.append(...slider('Schade vanaf', 'damage', 0, 100, 1, 0, v => v + '%'));
      if (found.length) tools.append(el('button', { onclick: change(() => { showLight = !showLight; }) },
        showLight ? 'Terug naar zwaarder' : `Toon ${found.length} lichter`));
    }
  }
  if (trashFilter === 'small') {
    const n = el('input', { type: 'number', min: 1, step: 100, value: limit(), ariaLabel: 'Lange rand in pixels' });
    n.onchange = change(() => { if (Number(n.value) > 0) store.set('edge', Math.round(n.value)); });
    tools.append(el('span', {}, 'Lange rand kleiner dan'), n, el('span', {}, 'px'));
  }
  if (trashFilter === 'blur') tools.append(...slider('Gevoeligheid', 'blur', 5, 400, 5, 60, v => String(v)));

  items = [...items].sort(byDate() ? (a, b) => b.dated - a.dated || a.taken - b.taken : (a, b) => a.path.localeCompare(b.path));
  tools.append(group(sw(!byDate(), 'Op map', () => store.set('order', 'map')), sw(byDate(), 'Op datum', () => store.set('order', 'date'))));
  order = items.map(i => i.id);
  tools.append(el('span', { className: 'grow' }),
    el('span', {}, `${nl(items.length)} bestanden · ${bytes(items.reduce((s, t) => s + t.size, 0))}`),
    el('button', { onclick: () => action('trash-check', {}) }, checked ? 'Opnieuw scannen' : 'Prullenbak scannen'),
    el('button', { disabled: !items.length, onclick: () => { order.forEach(id => selected.add(id)); mark(); } }, 'Alles selecteren'));
  if (checked && unchecked) content.append(el('p', { className: 'note' },
    `${nl(unchecked)} bestanden zijn daarna weggegooid en nog niet gecontroleerd.`));
  if (items.length) {
    const grid = el('div', { className: 'card grid' });
    content.append(grid);
    fill(grid, items, i => tile(i), 200);
  } else empty('Niets gevonden');
  renderBar();
}

/* vergelijken */
const KINDS = [['remove', 'Dubbel'], ['better', 'Beter'], ['add', 'Aanvullen'], ['doubt', 'Twijfel']];
let kind = 'remove';
let flipped = new Set();   // afwijkingen van het voorstel: zeker staat aan, twijfel uit
const chosen = i => i.sure !== flipped.has(i.id);
const kindOf = i => i.sure ? i.action : 'doubt';
let cmp = { a: null, b: null };

async function renderCompare() {
  const mine = renderId;
  if (!plans.compare && !running) working('Bezig met berekenen…');
  const set = plans.set ??= await api('compare');
  if (mine !== renderId) return;
  cmp = { a: cmp.a ?? set.a, b: cmp.b ?? set.b };
  if (data.unread && !busy && !running) return action('read', {});
  const p = plans.compare ??= await api('compare/plan', {});
  if (mine !== renderId) return;

  const path = f => f === null || f === undefined ? 'Nog niet gekozen' : '/' + f;
  const row = (key, label) => el('div', { className: 'side' }, el('b', {}, label), el('span', {}, path(cmp[key])),
    el('button', { onclick: () => pick(cmp[key] || '', 'Deze map kiezen', f => { cmp[key] = f; render(); }) }, 'Kies'));
  const changed = cmp.a !== p.a || cmp.b !== p.b;
  const start = el('button', { className: p.ready && !changed ? '' : 'primary', disabled: cmp.a === null || cmp.b === null || running, onclick: async () => {
    try { await api('compare/scan', cmp); plans = {}; } catch (e) { return ask(e.message, 'Sluiten'); }
    flipped.clear(); running = true; poll();
  } }, p.ready && !changed ? 'Opnieuw vergelijken' : 'Vergelijken');
  const content = $('#content');
  content.replaceChildren(el('div', { className: 'card sides' }, row('a', 'A · hoofdopslag'), row('b', 'B · opruimen'), el('div', { className: 'go' }, start)));
  $('#tools').replaceChildren();
  if (running) return content.append(el('p', { className: 'note' }, 'Bezig met scannen. Het voorstel verschijnt als de scan klaar is.'));
  if (!p.ready || changed) return;

  const of = k => p.items.filter(i => kindOf(i) === k);
  if (!of(kind).length) kind = (KINDS.find(([k]) => of(k).length) || KINDS[0])[0];
  const picked = () => p.items.filter(chosen);
  const go = el('button', { className: 'primary', onclick: async () => {
    const list = picked(), n = k => list.filter(i => i.action === k).length;
    const text = `${nl(n('remove'))} dubbele uit B naar de prullenbak\n${nl(n('better'))} betere uit B naast de versie in A zetten\n${nl(n('add'))} van B naar A verplaatsen`;
    if (await ask(text, 'Uitvoeren')) { flipped.clear(); await action('compare/run', { ids: list.map(i => i.id) }); }
  } });
  const count = () => { go.textContent = `Uitvoeren (${nl(picked().length)})`; go.disabled = !picked().length; };
  count();
  $('#tools').replaceChildren(el('div', { className: 'switch' }, ...KINDS.map(([k, label]) =>
      el('button', { className: k === kind ? 'on' : '', disabled: !of(k).length, onclick: () => { kind = k; drawnFor = ''; render(); } }, `${label} ${nl(of(k).length)}`))),
    el('span', { className: 'grow' }), ...undoButton(p.undo), go);
  content.append(el('p', { className: 'note' }, `Alleen in B en niet in een periode van A: ${nl(p.only)} blijven staan.` +
    (p.skipped ? ` ${nl(p.skipped)} onleesbare bestanden en niet-foto's blijven ook staan.` : '')));
  const list = of(kind);
  if (!list.length) return content.append(el('div', { className: 'card empty' }, p.items.length ? 'Niets in deze lijst' : 'Niets te doen'));
  const all = on => () => { list.forEach(i => (i.sure === on) ? flipped.delete(i.id) : flipped.add(i.id)); render(); };
  content.append(el('p', { className: 'note' }, el('button', { onclick: all(true) }, 'Alles aan'), ' ', el('button', { onclick: all(false) }, 'Alles uit')));
  const card = el('div', { className: 'card' });
  content.append(card);
  order = list.flatMap(i => i.aid ? [i.id, i.aid] : [i.id]);
  const shot = (tag, id, v, file, w, h, size, status, taken) => el('div', { className: 'shot' },
    el('img', { loading: 'lazy', alt: '', src: `/api/thumb/${id}?v=${v}`, onclick: e => { e.preventDefault(); view(id); } }),
    el('div', {}, el('span', {}, el('b', {}, tag + ' '), file),
      el('small', { className: status === 2 ? 'bad' : status ? 'warn' : '' }, `${taken ? date(taken) : 'geen opnamedatum'} · ${w} × ${h} · ${bytes(size)}${status === 2 ? ' · kapot' : status ? ' · twijfel' : ''}`)));
  const WHAT = { remove: 'Weg uit B', better: 'Naast A', add: 'Naar A' };
  fill(card, list, i => {
    const box = el('input', { type: 'checkbox', checked: chosen(i), ariaLabel: WHAT[i.action] });
    box.onchange = () => { box.checked === i.sure ? flipped.delete(i.id) : flipped.add(i.id); count(); };
    return el('label', { className: 'match' }, box, shot('B', i.id, i.bv, i.b, i.bw, i.bh, i.bs, i.bstate, i.bt),
      el('span', { className: 'verb' }, WHAT[i.action]),
      i.a ? shot(i.a.startsWith(p.a ? p.a + '/' : '') ? 'A' : 'B', i.aid, i.av, i.a, i.aw, i.ah, i.as, i.astate, i.at)
        : el('div', { className: 'shot' }, el('div', {}, el('span', {}, el('b', {}, 'A '), i.target), el('small', {}, 'ontbreekt nu'))));
  }, 100);
}

/* hernoemen */
let renderId = 0;
let renameIds = [];      // leeg = de hele collectie
async function renderRename() {
  const mine = renderId;
  const p = await api('plan', { ids: renameIds });
  if (mine !== renderId) return;
  const total = p.groups.reduce((n, g) => n + g.length, 0);
  $('#tools').replaceChildren(
    ...(renameIds.length ? [el('button', { onclick: () => { renameIds = []; render(); } }, 'Toon alle foto\'s')] : []),
    el('span', { className: 'grow' }),
    el('span', {}, `${total} bestanden`),
    ...undoButton(p.undo),
    el('button', { className: 'primary', disabled: !total || running, onclick: async () => {
      if (await ask(`${total} bestanden hernoemen?`, 'Hernoemen')) await action('rename', { ids: renameIds });
    } }, 'Hernoemen'));
  const notes = [p.stale && `${p.stale} foto's eerst opnieuw scannen.`,
    p.unchanged && `${p.unchanged} hebben al de juiste naam.`,
    p.undated.length && `${p.undated.length} zonder opnamedatum blijven ongewijzigd.`].filter(Boolean);
  const content = $('#content');
  content.replaceChildren();
  if (notes.length) content.append(el('p', { className: 'note', title: p.undated.slice(0, 40).join('\n') }, notes.join(' ')));
  if (!total) return empty('Niets te hernoemen');
  moveList(p.groups);
}

const undoButton = u => u.count ? [el('button', { onclick: async () => {
  if (await ask(`De laatste keer ${u.what} (${u.count} bestanden) ongedaan maken?`, 'Ongedaan maken')) await action('undo', { what: u.what });
} }, 'Ongedaan maken')] : [];

function moveList(groups) {
  const body = el('tbody');
  $('#content').append(el('div', { className: 'card' }, el('table', { className: 'plan' }, body)));
  fill(body, groups.flat(), ([a, b]) => el('tr', {}, el('td', {}, a), el('td', {}, '→ ' + b)), 300);
}

/* sorteren */
let allMoves = false;
const day = d => new Date(d + 'T12:00').toLocaleDateString('nl-NL', { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric' });
const photoCount = n => `${nl(n)} ${n === 1 ? 'foto' : 'foto\'s'}`;

async function renderSort() {
  const mine = renderId;
  if (data.unread && !busy && !running) return action('read', {});
  if (!plans.sort) working('Bezig met berekenen…');
  const p = plans.sort ??= await api('sortplan', {});
  if (mine !== renderId) return;
  const month = p.by === 'month';
  const total = p.groups.reduce((n, g) => n + g.length, 0);
  const sw = (text, on, click) => el('button', { className: on ? 'on' : '', onclick: async () => { await click(); drawnFor = ''; render(); } }, text);
  const by = (text, value) => sw(text, !allMoves && p.by === value, async () => { allMoves = false; await api('sortplan', { by: value }); plans.sort = null; });
  $('#tools').replaceChildren(el('div', { className: 'switch' }, by('Per maand', 'month'), by('Per dag', 'day'),
      sw('Alle verplaatsingen', allMoves, () => { allMoves = true; })),
    el('span', { className: 'grow' }),
    el('span', {}, `${nl(total)} te verplaatsen`),
    ...undoButton(p.undo),
    el('button', { className: 'primary', disabled: !total || running, onclick: async () => {
      // eerst de laatst getypte naam bewaren, dan het voorstel opnieuw tellen
      await saving;
      const now = await api('sortplan', {});
      const n = now.groups.reduce((s, g) => s + g.length, 0);
      if (await ask(`${nl(n)} bestanden verplaatsen naar ${now.by === 'month' ? 'maandmappen' : 'datummappen'}?`, 'Sorteren')) await action('sort', {});
    } }, 'Sorteren'));

  const path = f => '/' + f;
  const notes = [`Foto's: ${path(p.photos)} · Mobiel: ${path(p.mobile)}`,
    p.photos && p.mobile === p.photos + '/Mobiel' && 'Je hebt een hele toegevoegde map gescand, daarom komt Mobiel erin te staan. Scan een map daarbinnen om Mobiel ernaast te krijgen.',
    p.stale && `${p.stale} bestanden eerst opnieuw scannen.`,
    p.undated.length && `${p.undated.length} zonder opnamedatum blijven staan.`,
    p.broken && `${p.broken} ${month ? 'niet te openen' : 'kapotte'} bestanden blijven staan.`].filter(Boolean);
  const content = $('#content');
  content.replaceChildren(...notes.map(n => el('p', { className: 'note' }, n)));
  if (!p.days.length && !p.graphics.count) return empty('Niets te sorteren');
  if (allMoves) return total ? moveList(p.groups) : empty('Alles staat al op zijn plek');

  if (p.graphics.count) content.append(el('div', { className: 'card day' },
    el('b', {}, 'Screenshots en logo\'s'), el('span', { className: 'grow' }), el('span', {}, `${nl(p.graphics.count)} bestanden`),
    el('button', { onclick: async () => { await api('view-folder', { tab: 'graphic', source: 'sort' }); tab = 'graphic'; await load(); } }, 'Bekijken')));
  if (!p.days.length) return;
  if (!month) content.append(el('p', { className: 'note' }, 'Geef een dag een naam. Dagen vlak na elkaar met dezelfde naam komen samen in één map.'));
  const card = el('div', { className: 'card' });
  content.append(card);
  const peek = d => el('div', { className: 'peek' }, ...d.thumbs.map(([id, v]) => el('img', { loading: 'lazy', alt: '', src: `/api/thumb/${id}?v=${v}`, onclick: () => view(id) })));
  const count = d => el('span', {}, [d.photos && photoCount(d.photos), d.mobile && `${nl(d.mobile)} mobiel`].filter(Boolean).join(' · '));
  fill(card, p.days, d => {
    if (month) return el('div', { className: 'day' },
      el('div', { className: 'when' }, el('b', {}, d.folder), count(d)), peek(d));
    const input = el('input', { type: 'text', value: d.name, placeholder: 'Naam, bijvoorbeeld Verjaardag', ariaLabel: 'Naam voor ' + day(d.day), maxLength: 60 });
    const where = el('small', {}, d.folder);
    input.onchange = () => {
      saving = saving.then(() => api('event', { day: d.day, name: input.value })).then(() => plans.sort = null).then(() => refreshFolders(mine));
    };
    const row = el('div', { className: 'day' },
      el('div', { className: 'when' }, el('b', {}, day(d.day)), count(d)),
      peek(d),
      el('div', { className: 'what' }, input, where));
    row.dataset.day = d.day;
    return row;
  }, 60);
  order = p.days.flatMap(d => d.thumbs.map(t => t[0]));
}

let saving = Promise.resolve();
// na een naam alleen de mapnamen verversen, zodat je gewoon verder kunt typen
async function refreshFolders(mine) {
  const p = await api('sortplan', {});
  if (mine !== renderId) return;
  const names = new Map(p.days.map(d => [d.day, d.folder]));
  document.querySelectorAll('[data-day]').forEach(row => { row.querySelector('small').textContent = names.get(row.dataset.day) ?? ''; });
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
  const slow = setTimeout(() => { shown = true; showJob(job); $('#jlabel').textContent = `${job.label}: overzicht bijwerken`; }, 500);
  await load();
  clearTimeout(slow);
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
  const pair = withPair;
  // meteen uit beeld; na afloop komt de werkelijke stand van de server
  const gone = new Set(pair ? ids.flatMap(id => [id, ...(byId.get(id)?.pair ?? [])]) : ids);
  data.items = data.items.filter(i => !gone.has(i.id));
  gone.forEach(id => byId.delete(id));
  for (const t of ['exact', 'similar']) if (data.groups[t]) data.groups[t] = present(data.groups[t]);
  busy = true;
  render();
  await action('trash', { ids, pair });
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
    bar.append(b('Verplaatsen', () => moveTo(ids)));
    const rescue = items.filter(i => i.preview).map(i => i.id);
    if (rescue.length) bar.append(b(`JPEG redden (${rescue.length})`, () => { selected.clear(); action('extract', { ids: rescue }); }));
    if (items.some(i => i.status)) bar.append(b('Is goed', () => { selected.clear(); action('approve', { ids, value: true }); }));
    if (items.some(i => !i.graphic)) bar.append(b('Geen foto', () => markPhoto(ids, true)));
    if (items.some(i => i.graphic)) bar.append(b('Is een foto', () => markPhoto(ids, false)));
    if (items.some(i => i.approved)) bar.append(b('Opnieuw beoordelen', () => { selected.clear(); action('approve', { ids, value: false }); }));
  }
  bar.append(el('button', { className: 'icon', title: 'Selectie wissen', onclick: () => { selected.clear(); mark(); } }, icon('close')));
}

function moveTo(ids) {
  pick(store.get('target', ''), 'Hierheen verplaatsen', async path => {
    store.set('target', path);
    selected.clear();
    await action('move', { ids, folder: path, name: $('#pnew').value, pair: withPair });
  }, true);
}

async function markPhoto(ids, value) {
  selected.clear();
  await api('nophoto', { ids, value });
  await load();
}

/* viewer */
let current = null;
function view(id) {
  const i = find(id);
  if (!i) return;
  current = id;
  $('#vname').textContent = i.path;
  $('#vmeta').textContent = [i.w ? `${i.w} × ${i.h}` : '', bytes(i.size), date(i.taken), ...i.reasons].filter(Boolean).join(' · ');
  $('#vimg').src = tab === 'trash' ? `/api/trash-view/${id}` : `/api/view/${id}?v=${i.v}`;
  const b = (text, fn, cls = '') => el('button', { className: cls, onclick: fn }, text);
  const pick = () => b(selected.has(id) ? 'Deselecteren' : 'Selecteren', () => { toggle(id); view(id); });
  if (tab === 'trash') {
    if (i.copy && i.copy !== '-') $('#vmeta').textContent += ' · staat ook in /' + i.copy;
    $('#vfoot').replaceChildren(b('‹ Vorige', () => step(-1)),
      b('Terugzetten', () => advance(() => { selected.delete(id); return action('restore', { ids: [id] }); }), 'primary'),
      pick(), b('Volgende ›', () => step(1)));
    if (!$('#viewer').open) $('#viewer').showModal();
    return;
  }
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
  const next = after.find(id => order.includes(id) && find(id));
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
  else if (tab === 'trash') return;
  else if (e.key === 'Delete' || e.key === 'Backspace') { e.preventDefault(); viewerTrash(current); }
  else if (e.key === 'r') viewerTurn(1);
  else if (e.key === 'g' && byId.get(current)?.status) viewerApprove(current);
});

/* map kiezen en scannen */
let folder = '';
async function browse(path) {
  const { folders, up, pick: choosable } = await api('folders?path=' + encodeURIComponent(path));
  folder = path;
  $('#crumb').textContent = path ? '/' + path : folders.length ? 'Toegevoegde mappen' : 'Nog geen mappen toegevoegd. Voeg er een toe in de instellingen van de container.';
  $('#pstart').disabled = !choosable;
  const li = (text, to) => el('li', { onclick: () => browse(to) }, text);
  $('#dirs').replaceChildren(
    ...(path ? [li('‹ Terug', up)] : []),
    ...folders.map(f => li(f, path ? path + '/' + f : f)));
}
let picked = null;
async function pick(from, label, done, canName = false, note = 'Verplaats je JPG en RAW samen, dan komt RAW in de submap RAW.') {
  picked = done;
  $('#pnew').hidden = !canName;
  $('#pnew').value = '';
  $('#pnote').hidden = !canName;
  $('#pnote').textContent = note;
  $('#pstart').textContent = label;
  try {
    try { await browse(from); } catch { await browse(''); }
  } catch (e) { return ask(e.message, 'Sluiten'); }
  $('#picker').showModal();
}
$('#pcancel').onclick = () => $('#picker').close();
$('#pstart').onclick = () => { $('#picker').close(); picked(folder); };
$('#cancel').onclick = () => api('cancel', {});

let timer, lastLoad = 0, scanning = false;
async function poll() {
  clearTimeout(timer);
  const s = await api('status');
  $('#progress').hidden = !s.running;
  if (scanning !== s.running) { scanning = s.running; renderWhere(); }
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
    running = false;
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
