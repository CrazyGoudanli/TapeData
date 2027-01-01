(() => {
'use strict';
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[c]);
const store = {get: k => { try { return JSON.parse(localStorage.getItem(k)); } catch { return null; } }, set: (k, v) => localStorage.setItem(k, JSON.stringify(v))};

const KINDS = {memory: '记忆', skill: '技能', mcp: 'MCP'};
const FOLDERS = {memory: 'memory', skill: 'skills', mcp: 'mcp'};
const SLUG_HINT = 'weekly-report', SLUG = 'pattern="[a-z0-9]+(-[a-z0-9]+)*" title="小写英文或数字，单词间用短横线"';
const HEAD = '说明.md';   // stands for the whole project folder: its switches are the folder's switches
const GLYPHS = {
  claude: '<path d="M12 3.5v17M3.5 12h17M6 6l12 12M18 6 6 18"/>',
  codex: '<path d="m5.5 7.5 4.5 4.5-4.5 4.5M13 17h5.5"/>',
  gemini: '<path fill="currentColor" stroke="none" d="M12 2c.9 5.6 4.4 9.1 10 10-5.6.9-9.1 4.4-10 10-.9-5.6-4.4-9.1-10-10 5.6-.9 9.1-4.4 10-10z"/>',
  cursor: '<path d="m12 3 8 4.5v9L12 21l-8-4.5v-9zM4 7.5l8 4.5 8-4.5M12 12v9"/>',
  pi: '<path d="M4.5 7.5h15M9 7.5V18M15.5 7.5V15q0 3 3 3"/>'
};

let data = null, files = [], mcps = [], byRel = {}, agents = [];
// files: memories and skills. MCP servers are tool settings, so they live on the settings page.
let query = '';
let editing = null;        // {rel?, dirty} while a text form is open
let route = [];
let talk = null;           // the AI conversation beside an open text form

/* ---------- data ---------- */
async function call(url, body, signal) {
  const res = await fetch(url, body ? {signal, method: 'POST', headers: {'Content-Type': 'application/json', ...(url.includes('/intake/') ? {'X-TapeData': 'intake'} : {})}, body: JSON.stringify(body)} : {});
  const out = await res.json();
  if (!res.ok) throw Error(out.error || '操作失败');
  return out;
}
function titleOf(f) {
  const h1 = f.category !== 'skill' && /^#\s+(.+)$/m.exec(f.preview || '');
  return (h1 ? h1[1] : f.name.replace(/\.md$/, '')).replace(/\s*[（(][A-Za-z .]+[）)]$/, '');
}
async function load() {
  data = await call('/api/personal');
  agents = data.library.agents.filter(a => a.installed);
  const all = [...data.docs, ...data.skills].map(f => {
    const kind = f.category === 'rule' ? 'memory' : f.category;
    const [root, folder, leaf] = f.rel_path.split('/'), inside = root === 'projects' ? {folder, head: leaf === HEAD} : {};
    return {...f, ...inside, category: kind, tone: f.always ? 'always' : kind, title: inside.head ? folder : titleOf(f)};
  }).sort((a, b) => (a.category === 'skill') - (b.category === 'skill') || Boolean(b.always) - Boolean(a.always) || a.title.localeCompare(b.title, 'zh'));
  files = all.filter(f => f.category !== 'mcp');
  mcps = all.filter(f => f.category === 'mcp');
  byRel = Object.fromEntries(all.map(f => [f.rel_path, f]));
  $('#tdImport').folders = data.projects.filter(p => p.ready).map(p => p.name);
}
const use = (f, id) => data.library.assets[f.rel_path]?.agents.find(a => a.agent_id === id);
const usedBy = f => agents.filter(a => use(f, a.id)?.mounted);
const canUse = f => { const a = data.library.assets[f.rel_path]; return Boolean(a) && (a.kind !== 'mcp' || a.configurable); };
const outs = rel => data.links.filter(l => l.from === rel && byRel[l.to]).map(l => byRel[l.to]);
const ins = rel => data.links.filter(l => l.to === rel && byRel[l.from]).map(l => byRel[l.from]);
const headOf = f => byRel[`projects/${f.folder}/${HEAD}`];
const inFolder = name => files.filter(f => f.folder === name && !f.head);
const readyFolders = () => data.projects.filter(p => p.ready).map(p => p.name);
const openFolder = (name, on = true) => store.set('td-folders', [...(store.get('td-folders') || []).filter(x => x !== name), ...(on ? [name] : [])]);
const kindLabel = f => f.head ? '项目' : KINDS[f.category] + (f.always ? ' · 每次都带' : '');
const kindTag = f => `<small class="kind ${f.category}">${KINDS[f.category]}</small>`;
const href = f => '#/f/' + encodeURI(f.rel_path);
const toolButton = (f, a) => {
  const lit = Boolean(use(f, a.id)?.mounted), tip = (lit ? '不再给 ' : '给 ') + a.name + ' 用';
  return `<button class="tool t-${a.id} ${lit ? 'on' : ''}" role="switch" aria-checked="${lit}" data-key="c-${esc(f.rel_path)}-${a.id}" data-rel="${esc(f.rel_path)}" data-connect="${a.id}" title="${esc(tip)}" aria-label="${esc(a.name + '，' + f.title)}"><svg viewBox="0 0 24 24">${GLYPHS[a.id] || ''}</svg></button>`;
};
const jack = (f, a) => {
  const lit = Boolean(use(f, a.id)?.mounted);
  return `<button class="jack t-${a.id}" role="switch" aria-checked="${lit}" data-key="c-${esc(f.rel_path)}-${a.id}" data-rel="${esc(f.rel_path)}" data-connect="${a.id}" title="${esc((lit ? '不再给 ' : '给 ') + a.name + ' 用')}" aria-label="${esc(a.name + '，' + f.title)}"></button>`;
};
const giveRow = (label, picked) => agents.length ? `<div class="give">${label}${agents.map(a => `<button type="button" class="tool t-${a.id} ${picked.includes(a.id) ? 'on' : ''}" role="switch" aria-checked="${picked.includes(a.id)}" data-give="${a.id}" title="${esc(a.name)}" aria-label="${esc(a.name)}"><svg viewBox="0 0 24 24">${GLYPHS[a.id] || ''}</svg></button>`).join('')}</div>` : '';
const bindGive = (el, picked) => $$('[data-give]', el).forEach(b => b.onclick = () => {
  const at = picked.indexOf(b.dataset.give);
  at < 0 ? picked.push(b.dataset.give) : picked.splice(at, 1);
  b.classList.toggle('on', at < 0); b.setAttribute('aria-checked', at < 0);
});
const bindConnect = el => $$('[data-connect]', el).forEach(b => b.onclick = () => {
  b.disabled = true;
  connect(byRel[b.dataset.rel], [b.dataset.connect], b.getAttribute('aria-checked') !== 'true').finally(() => { b.disabled = false; });
});
const bindTake = el => $$('[data-take]', el).forEach(b => b.onclick = async () => {
  const [kind, ...id] = b.dataset.take.split(':');
  b.disabled = true;
  try {
    const res = await call('/api/library/import', {kind, id: id.join(':')});
    await refresh();
    toast('已收进来，现在可以给其他工具用了', {action: '打开', run: () => go(href(byRel[res.rel_path]))});
  } catch (e) { fail(e); b.disabled = false; }
});
const icon = (id, on, sm) => `<span class="tool t-${id} ${on ? 'on' : ''} ${sm ? 'sm' : ''}"><svg viewBox="0 0 24 24">${GLYPHS[id] || '<circle cx="12" cy="12" r="6"/>'}</svg></span>`;

/* ---------- feedback ---------- */
function toast(text, {err, action, run} = {}) {
  const el = document.createElement('div');
  el.className = 'toast' + (err ? ' err' : '');
  el.append(text);
  if (action) {
    const b = document.createElement('button');
    b.textContent = action;
    b.onclick = () => { el.remove(); run(); };
    el.append(b);
  }
  const box = $('#toasts');
  // Only the latest undo is offered, so it always means the last action.
  box.replaceChildren(el);
  setTimeout(() => el.remove(), action || err ? 7000 : 3000);
}
const fail = e => toast(e.message, /\.env|环境变量/.test(e.message) ? {err: true, action: '去填写', run: () => go('#/settings')} : {err: true});
const undoable = (text, undo) => toast(text, {action: '撤销', run: async () => {
  try { await call('/api/undo', {token: undo.token}); await refresh(); toast('已撤销'); } catch (e) { fail(e); }
}});

async function connect(f, ids, on, quiet) {
  try {
    const res = await call('/api/library/toggle', {rel_path: f.rel_path, agents: ids, enable: on});
    await refresh();
    if (res.warnings?.length) return toast(res.warnings.join('；'), {err: true});
    if (quiet) return;
    const who = ids.length > 1 ? ids.length + ' 个工具' : agents.find(a => a.id === ids[0]).name;
    toast(on ? `${who} 可以用「${f.title}」了` : `${who} 不再使用「${f.title}」`, {action: '撤销', run: () => connect(byRel[f.rel_path], ids, !on, true)});
  } catch (e) { fail(e); }
}

/* ---------- routing ---------- */
const go = h => { location.hash === h ? render() : location.hash = h; };
function guard() { return !editing?.dirty || confirm('还有没保存的修改，要放弃吗？'); }
let lastHash = location.hash;
addEventListener('hashchange', () => {
  if (location.hash === lastHash) return;
  if (!guard()) { history.replaceState(null, '', lastHash || '#/'); return; }
  lastHash = location.hash;
  editing = null;
  render();
  scrollTo(0, 0);
});
addEventListener('beforeunload', e => { if (editing?.dirty) e.preventDefault(); });
const narrow = matchMedia('(max-width:900px)');
narrow.addEventListener('change', () => { if (!editing) render(); });

async function refresh() {
  await load();
  editing ? renderRack() : render();
}
function render() {
  if (!data) return;
  closePicker();
  talk?.stop(); talk = null;
  route = decodeURI(location.hash).replace(/^#\/?/, '').split('/').filter(Boolean);
  const [page, ...rest] = route;
  // Wide screens always have something open beside the list; phones show the list first.
  if (!page && files.length && !narrow.matches) {
    const last = byRel[store.get('td-last')];
    history.replaceState(null, '', href(files.includes(last) ? last : files[0]));
    lastHash = location.hash;
    return render();
  }
  document.body.dataset.page = page || (files.length ? 'home' : 'empty');
  $$('.tabs a').forEach(a => a.dataset.tab === page ? a.setAttribute('aria-current', 'page') : a.removeAttribute('aria-current'));
  const key = document.activeElement?.dataset?.key;
  const view = $('#view');
  renderRack();
  if (page === 'graph') renderGraph(view);
  else if (page === 'settings') renderSettings(view);
  else if (page === 'new') renderNew(view);
  else if (page === 'inbox') renderInbox(view);
  else if (page === 'f') renderDoc(view, rest.join('/'));
  else if (files.length) view.replaceChildren();
  else {
    view.innerHTML = '<div class="empty"><b>这里还没有内容</b>写下你的偏好、习惯或常用流程，各个 AI 都能用上<br><button class="primary" id="emptyNew">写第一份</button></div>';
    $('#emptyNew').onclick = () => create();
  }
  if (key) $(`[data-key="${CSS.escape(key)}"]`)?.focus({preventScroll: true});
}

/* ---------- list ---------- */
// Rows are content, columns are tools, and each circle is the switch between them.
function renderRack() {
  const box = $('#list'), q = query.trim().toLowerCase(), key = document.activeElement?.dataset?.key;
  const open = route[0] === 'f' ? route.slice(1).join('/') : '', drafts = data.inbox.length;
  const hit = f => !q || [f.title, f.name, f.note, f.preview, f.rel_path].join(' ').toLowerCase().includes(q);
  const groups = [['每次都带', f => f.always], ['用到再读', f => f.category === 'memory' && !f.always && !f.folder], ['技能', f => f.category === 'skill' && !f.folder]]
    .map(([name, pick]) => [name, files.filter(f => pick(f) && hit(f))]).filter(g => g[1].length);
  const unfolded = store.get('td-folders') || [];
  // While searching, a folder shows up for its own name or for anything inside it.
  const folders = data.projects.map(({name}) => { const head = byRel[`projects/${name}/${HEAD}`], all = inFolder(name), kids = all.filter(hit); return {name, head, all, kids, show: q ? kids.length > 0 : unfolded.includes(name), ok: !q || kids.length || name.toLowerCase().includes(q) || (head && hit(head))}; }).filter(p => p.ok);
  const row = (f, cls = '') => `<div class="item ${cls}" ${f.rel_path === open ? 'aria-current="true"' : ''}><a href="${esc(href(f))}" data-key="o-${esc(f.rel_path)}" title="${esc(f.note || f.title)}">${esc(f.title)}</a>${f.folder && !f.head ? kindTag(f) : agents.map(a => jack(f, a)).join('')}</div>`;
  const section = ([name, list]) => `<h2>${name}</h2>${list.map(f => row(f)).join('')}`;
  const shelf = q && !folders.length ? '' : `<h2 class="with">项目<button class="plain" id="addFolder" aria-label="新建项目文件夹">新建文件夹</button></h2>
    ${folders.map(p => `<div class="fold"><button class="caret" data-fold="${esc(p.name)}" data-key="fold-${esc(p.name)}" aria-expanded="${p.show}" aria-label="${p.show ? '收起' : '展开'} ${esc(p.name)}"><svg viewBox="0 0 24 24"><path d="m9 6 6 6-6 6"/></svg></button>${p.head ? row(p.head, 'folder') : `<div class="item folder"><a href="#/new" data-mend="${esc(p.name)}" title="还没有说明，AI 不知道什么时候用">${esc(p.name)}</a></div>`}</div>
      ${p.show ? p.kids.map(f => row(f, 'kid')).join('') + (q || p.all.length ? '' : `<p class="none kid">还是空的</p>`) : ''}`).join('')}
    ${!q && !folders.length ? '<p class="none">做同一类项目时才用的记忆和技能，放在一个文件夹里</p>' : ''}`;
  const ignored = store.get('td-ignored') || [];
  const found = data.library.discovered.skills.filter(d => !ignored.includes(d.kind + ':' + d.id) && (!q || d.name.toLowerCase().includes(q)));
  box.style.setProperty('--n', agents.length);
  box.innerHTML = `${drafts ? `<a class="inbox-bar" href="#/inbox" ${route[0] === 'inbox' ? 'aria-current="page"' : ''}><b>${drafts} 条草稿等你确认</b><span>去看看</span></a>` : ''}
    ${(groups.length || folders.length) && agents.length ? `<div class="item cols"><span></span>${agents.map(a => `<span class="t-${a.id}" title="${esc(a.name)}"><svg viewBox="0 0 24 24" role="img" aria-label="${esc(a.name)}">${GLYPHS[a.id] || ''}</svg></span>`).join('')}</div>` : ''}
    ${groups.filter(g => g[0] !== '技能').map(section).join('')}${shelf}${groups.filter(g => g[0] === '技能').map(section).join('')}
    ${found.length ? `<h2>在工具里发现的技能</h2>${found.map(d => { const id = esc(d.kind + ':' + d.id); return `<div class="found"><span title="${esc(d.name)}">${esc(d.name)}</span><button class="plain" data-ignore="${id}">忽略</button><button class="plain strong" data-take="${id}">收进来</button></div>`; }).join('')}` : ''}
    ${q && !groups.length && !folders.length && !found.length ? `<p class="none">没有找到「${esc(query)}」，换个词试试</p>` : ''}`;
  bindConnect(box); bindTake(box);
  if ($('#addFolder')) $('#addFolder').onclick = () => createFolder();
  $$('[data-mend]', box).forEach(b => b.onclick = e => { e.preventDefault(); createFolder(b.dataset.mend); });
  $$('[data-fold]', box).forEach(b => b.onclick = () => { if (q) return; openFolder(b.dataset.fold, !unfolded.includes(b.dataset.fold)); renderRack(); });
  $$('[data-ignore]', box).forEach(b => b.onclick = () => { store.set('td-ignored', [...ignored, b.dataset.ignore]); renderRack(); });
  if (key) $(`[data-key="${CSS.escape(key)}"]`, box)?.focus({preventScroll: true});
}

/* ---------- markdown ---------- */
function splitDoc(text, f) {
  let body = text.replace(/^---\n[\s\S]*?\n---\n/, '').trimStart(), heading = '', lead = '';
  const h = /^#\s+(.+)\n*/.exec(body);
  if (h) { heading = h[1]; body = body.slice(h[0].length); }
  const quote = /^((?:>.*\n?)+)\n*/.exec(body);
  if (quote) { lead = quote[1].replace(/^>\s?/gm, '').trim(); body = body.slice(quote[0].length); }
  return {heading, lead: lead || f.note || '', body};
}
function inliner(rel) {
  const map = new Map();
  for (const l of data.links) if (l.from === rel) for (const m of l.mentions) if (byRel[l.to]) map.set(m[2], l.to);
  const safe = s => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const names = [...map.keys()].sort((a, b) => b.length - a.length).map(safe);
  const re = new RegExp((names.length ? '`(' + names.join('|') + ')`|(' + names.join('|') + ')|' : '()()') .replace('()()', '(?!)()()|') +
    '`([^`]+)`|\\*\\*(.+?)\\*\\*|\\[([^\\]]+)\\]\\(([^)\\s]+)\\)|(?<![*\\w])\\*([^*]+)\\*(?!\\w)', 'g');
  const ref = raw => { const f = byRel[map.get(raw)]; return `<a class="ref ${f.tone}" href="${esc(href(f))}">${esc(f.title)}</a>`; };
  const run = s => {
    let out = '', at = 0;
    for (const m of s.matchAll(re)) {
      out += esc(s.slice(at, m.index));
      at = m.index + m[0].length;
      const [, tick, bare, code, bold, label, url, em] = m;
      if (tick || bare) out += ref(tick || bare);
      else if (code) out += `<code>${esc(code)}</code>`;
      else if (bold) out += `<strong>${run(bold)}</strong>`;
      else if (em) out += `<em>${run(em)}</em>`;
      else if (map.has(url)) out += ref(url);
      else out += /^https?:/.test(url) ? `<a href="${esc(url)}" target="_blank" rel="noreferrer">${esc(label)}</a>` : esc(label);
    }
    return out + esc(s.slice(at));
  };
  return run;
}
function markdown(text, rel) {
  const inline = inliner(rel), lines = text.split('\n'), item = /^(\s*)([-*+]|\d+[.)])\s+(.*)$/;
  let out = '', i = 0;
  const list = indent => {
    const ordered = /\d/.test(item.exec(lines[i])[2]);
    let html = ordered ? '<ol>' : '<ul>';
    while (i < lines.length) {
      const m = item.exec(lines[i]);
      if (!m || m[1].length < indent || /\d/.test(m[2]) !== ordered) break;
      let body = inline(m[3].replace(/^\[ \]\s/, '☐ ').replace(/^\[x\]\s/i, '☑ '));
      i++;
      while (i < lines.length && lines[i].trim()) {
        const next = item.exec(lines[i]);
        if (next) { if (next[1].length <= m[1].length) break; body += list(next[1].length); }
        else if (/^\s+\S/.test(lines[i]) && !/^\s*```/.test(lines[i])) body += '<br>' + inline(lines[i++].trim());
        else break;
      }
      html += `<li>${body}</li>`;
      if (!lines[i]?.trim() && item.test(lines[i + 1] || '')) i++;
    }
    return html + (ordered ? '</ol>' : '</ul>');
  };
  while (i < lines.length) {
    const line = lines[i];
    let m;
    if (!line.trim()) i++;
    else if ((m = /^\s*```/.exec(line))) {
      const code = [];
      for (i++; i < lines.length && !/^\s*```/.test(lines[i]); i++) code.push(lines[i]);
      i++;
      out += `<pre><code>${esc(code.join('\n'))}</code></pre>`;
    } else if ((m = /^(#{1,6})\s+(.*)$/.exec(line))) { const n = Math.min(m[1].length, 4); out += `<h${n}>${inline(m[2])}</h${n}>`; i++; }
    else if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) { out += '<hr>'; i++; }
    else if (item.test(line)) { const at = i; out += list(item.exec(line)[1].length); if (i === at) i++; }
    else if (/^>/.test(line)) {
      const quote = [];
      while (/^>/.test(lines[i] || '')) quote.push(lines[i++].replace(/^>\s?/, ''));
      out += `<blockquote>${quote.map(inline).join('<br>')}</blockquote>`;
    } else if (/^\s*\|/.test(line) && /^\s*\|?[\s:|-]+$/.test(lines[i + 1] || '')) {
      const cells = s => s.trim().replace(/^\||\|$/g, '').split('|').map(c => inline(c.trim()));
      out += `<table><tr>${cells(line).map(c => `<th>${c}</th>`).join('')}</tr>`;
      for (i += 2; /^\s*\|/.test(lines[i] || ''); i++) out += `<tr>${cells(lines[i]).map(c => `<td>${c}</td>`).join('')}</tr>`;
      out += '</table>';
    } else {
      const para = [line]; i++;
      while (lines[i]?.trim() && !/^(#{1,6}\s|>|\s*```|\s*\|)/.test(lines[i]) && !item.test(lines[i])) para.push(lines[i++]);
      out += `<p>${para.map(inline).join('<br>')}</p>`;
    }
  }
  return out;
}

/* ---------- document ---------- */
let opened = '';
async function renderDoc(view, rel) {
  const f = byRel[rel];
  if (!f) { view.innerHTML = '<div class="empty"><b>这份内容不在了</b>可能已被删除或改名</div>'; return; }
  if (files.includes(f)) store.set('td-last', rel);
  if (f.folder && route.at(-1) !== opened) { openFolder(f.folder); renderRack(); }
  opened = route.at(-1);
  const hash = location.hash;
  let file, logs;
  try { [file, logs] = await Promise.all([call('/api/file?path=' + encodeURIComponent(f.abs_path)), call('/api/logs?limit=5&target=' + encodeURIComponent(rel))]); }
  catch (e) { return fail(e); }
  if (location.hash !== hash || editing) return;
  const {heading, lead, body} = splitDoc(file.content, f);
  const to = outs(rel), from = ins(rel), lost = data.missing.filter(m => m.from === rel);
  const general = '通用' + KINDS[f.category];
  const moveTo = f.category === 'mcp' || f.head ? [] : [...(f.folder ? [['/', general]] : []), ...readyFolders().filter(n => n !== f.folder).map(n => ['/' + n, n])];
  const relRow = x => `<a class="rel" href="${esc(href(x))}">${esc(x.title)}</a>`;

  view.innerHTML = `<div class="doc ${f.tone}">
    <article class="sheet">
      ${f.folder && !f.head ? `<p class="where">${kindTag(f)}${esc(f.folder)}</p>` : ''}
      <div class="sheet-head"><h1>${esc(f.title)}</h1><button class="primary" id="edit">编辑</button></div>
      <p class="lead">${inliner(rel)(lead)}</p>
      ${f.head ? ['memory', 'skill'].map(k => `<div class="inside"><h2>${KINDS[k]}<button class="plain strong" data-add="${k}">新建${KINDS[k]}</button></h2>${inFolder(f.folder).filter(x => x.category === k).map(x => `<a class="row" href="${esc(href(x))}"><span>${esc(x.title)}<small>${esc(x.note)}</small></span></a>`).join('') || `<p class="none">${k === 'memory' ? '还没有。这类项目的背景、规范和经验放这里。' : '还没有。可以反复照着做的操作步骤放这里。'}</p>`}</div>`).join('') : ''}
      <div class="md">${heading && f.category === 'skill' && heading !== f.title ? `<h2>${esc(heading)}</h2>` : ''}${markdown(body, rel)}</div>
    </article>
    <aside class="side">
      <section class="box" id="who">${whoBox(f)}</section>
      <section class="box"><h2>关联${files.includes(f) ? '<button class="plain" id="inGraph">看关系图</button>' : ''}</h2>
        ${to.length ? '<h3>它用到了</h3>' + to.map(relRow).join('') : ''}
        ${from.length ? '<h3>用到它的</h3>' + from.map(relRow).join('') : ''}
        ${lost.length ? '<h3>找不到的引用</h3>' + lost.map(m => `<p class="none">${esc(m.path)}</p>`).join('') : ''}
        ${to.length || from.length || lost.length ? '' : '<p class="none">还没有关联。编辑时输入 @ 就能引用其他内容。</p>'}
      </section>
      ${logs.logs.length ? `<section class="box"><h2>最近改动</h2>${logs.logs.map(l => `<p class="log">${esc(l.summary)}<small>${esc(l.created_at.slice(0, 16))} · ${esc(l.action === '工具分发' ? '工具' : l.action)}</small></p>`).join('')}</section>` : ''}
      <div class="file-actions"><code>${esc(rel)}</code><button class="plain" id="reveal">在访达中显示</button>${moveTo.length ? `<select class="plain" id="move" aria-label="移到其他位置"><option value="">移到…</option>${moveTo.map(([v, t]) => `<option value="${esc(v)}">${esc(t)}</option>`).join('')}</select>` : ''}${f.category === 'memory' && !f.head ? '<button class="plain" id="toSkill">改成技能</button>' : ''}${f.head ? '<button class="plain" id="rename">改名</button>' : ''}<button class="plain bad" id="remove">${f.head ? '删除文件夹' : '删除'}</button></div>
    </aside></div>`;

  $('#edit').onclick = () => startEdit(f, file);
  if ($('#inGraph')) $('#inGraph').onclick = () => { store.set('td-graph-focus', rel); go('#/graph'); };
  $('#reveal').onclick = () => call('/api/open', {path: f.abs_path, reveal: true}).catch(fail);
  $('#remove').onclick = async () => {
    try {
      const res = await call('/api/file/delete', {rel_path: rel});
      const n = f.head ? inFolder(f.folder).length : 0, up = f.folder && !f.head && headOf(f);
      await load(); go(up ? href(up) : '#/');
      undoable(`已删除「${f.title}」${n ? `和里面的 ${n} 份内容` : ''}`, res.undo);
    } catch (e) { fail(e); }
  };
  const moved = async (url, body, text) => {
    try { const res = await call(url, body); await load(); go(href(byRel[res.rel_path])); undoable(text, res.undo); return true; } catch (e) { fail(e); }
  };
  if ($('#move')) $('#move').onchange = async e => {
    const to = e.target.value.slice(1);
    if (!await moved('/api/file/move', {rel_path: rel, folder: to}, `已移到${to ? `「${to}」` : general}`)) e.target.value = '';
  };
  $$('[data-add]').forEach(b => b.onclick = () => { newForm = {...blank(b.dataset.add), folder: f.folder}; go('#/new'); });
  // Turns the title into a one-line form.
  const askName = (attrs, button, submit) => {
    const box = document.createElement('form');
    box.className = 'rename';
    box.innerHTML = `<input class="title" required maxlength="80" autocomplete="off" ${attrs}><button type="button" class="soft">取消</button><button class="primary">${button}</button>`;
    $('.sheet-head').replaceChildren(box);
    const input = $('input', box);
    input.focus(); input.select(); box.scrollIntoView({block: 'nearest'});
    input.onkeydown = e => { if (e.key === 'Escape') { e.stopPropagation(); render(); } };
    $('.soft', box).onclick = () => render();
    box.onsubmit = e => { e.preventDefault(); submit(input.value.trim()); };
  };
  if ($('#rename')) $('#rename').onclick = () => askName(`aria-label="文件夹名称" value="${esc(f.folder)}"`, '改名', async to => {
    const name = f.folder, shown = (store.get('td-folders') || []).includes(name);
    if (to === name) return render();
    if (await moved('/api/project/rename', {folder: name, name: to}, `已改名为「${to}」`) && shown) { openFolder(name, false); openFolder(to); renderRack(); }
  });
  if ($('#toSkill')) $('#toSkill').onclick = () => askName(`aria-label="技能名称" placeholder="技能的英文名，如 ${SLUG_HINT}" ${SLUG}`, '改成技能', name => moved('/api/file/to-skill', {rel_path: rel, name}, '已改成技能，正文没有变'));
  bindWho(f);
}
function whoBox(f) {
  const asset = data.library.assets[f.rel_path];
  if (!asset) return '';
  if (f.folder && !f.head) {
    const users = usedBy(f);
    return `<h2>给谁用</h2><p class="none">跟着文件夹走，${users.length ? users.map(a => esc(a.name)).join('、') + ' 做这类项目时能用到。' : '现在还没有给任何工具用。'}</p>${headOf(f) ? `<a class="rel" href="${esc(href(headOf(f)))}">打开「${esc(f.folder)}」</a>` : ''}`;
  }
  if (!canUse(f)) return `<h2>给谁用</h2><p class="none">${esc(asset.error || '正文里还没有 JSON 配置，补上后才能给工具用。')}</p>`;
  const all = agents.length > 1 && usedBy(f).length < agents.length;
  const need = (asset.required_vars || []).filter(v => !v.is_set);
  const via = a => f.category === 'memory' && !f.head && ins(f.rel_path).find(x => use(x, a.id)?.mounted);
  return `<h2>给谁用${all ? '<button class="plain" id="allOn">全部</button>' : ''}</h2>
    ${need.length ? `<p class="none">还缺密钥 ${need.map(v => esc(v.name)).join('、')}，<a href="#/settings" style="text-decoration:underline">去填写</a></p>` : ''}
    ${agents.map(a => {
      const u = use(f, a.id), by = !u.mounted && via(a);
      const note = u.mounted && !u.in_sync ? '工具里的配置和这里不同' : /冲突/.test(u.status) ? '工具里已有同名技能' : by ? `已能通过「${by.title}」读到` : '';
      return `<button class="row" role="switch" data-key="w-${a.id}" data-who="${a.id}" aria-checked="${u.mounted}"><svg class="mark t-${a.id}" viewBox="0 0 24 24">${GLYPHS[a.id] || ''}</svg><span>${esc(a.name)}${note ? `<small>${esc(note)}</small>` : ''}</span><span class="jack t-${a.id}"></span></button>`;
    }).join('') || '<p class="none">没有检测到 AI 工具</p>'}
    ${f.head ? '<p class="none" style="margin-top:12px">打开后，AI 平时只知道有这个文件夹，做这类项目时才去读里面的内容。</p>' : f.category === 'memory' ? `<h3>AI 怎么读</h3><div class="seg"><button data-load="" aria-pressed="${!f.always}">用到再读</button><button data-load="1" aria-pressed="${Boolean(f.always)}">每次都带</button></div>` : ''}
    ${f.category === 'skill' && data.library.router.enabled ? `<div class="seg"><button data-mode="direct" aria-pressed="${asset.route_mode === 'direct'}">一直带着</button><button data-mode="routed" aria-pressed="${asset.route_mode !== 'direct'}">用到再读</button></div>` : ''}`;
}
function bindWho(f) {
  $$('[data-load]').forEach(b => b.onclick = async () => {
    if (Boolean(b.dataset.load) === Boolean(f.always)) return;
    try { const res = await call('/api/memory/load', {rel_path: f.rel_path, always: Boolean(b.dataset.load)}); await refresh(); undoable(b.dataset.load ? '以后每次对话都会带上它' : '以后用到时才会读它', res.undo); } catch (e) { fail(e); }
  });
  $$('[data-who]').forEach(b => b.onclick = () => { b.disabled = true; connect(f, [b.dataset.who], b.getAttribute('aria-checked') !== 'true').finally(() => { b.disabled = false; }); });
  if ($('#allOn')) $('#allOn').onclick = e => { e.target.disabled = true; connect(f, agents.filter(a => !use(f, a.id).mounted).map(a => a.id), true); };
  $$('[data-mode]').forEach(b => b.onclick = async () => {
    try { await call('/api/library/skill-mode', {rel_path: f.rel_path, mode: b.dataset.mode}); await refresh(); } catch (e) { fail(e); }
  });
}
function startEdit(f, file) {
  editing = {rel: f.rel_path, dirty: false};
  const sheet = $('.sheet');
  $('.doc').classList.add('editing');
  sheet.innerHTML = `<div class="diff" id="changes" tabindex="0" aria-label="改动" hidden></div><textarea class="editor" aria-label="正文" spellcheck="false"></textarea>
    <div class="edit-bar"><span>输入 @ 引用其他内容</span><div class="seg" id="look" hidden><button data-look="">正文</button><button data-look="1">改动</button></div>${f.category === 'mcp' ? '<button class="soft" id="tpl">插入配置模板</button>' : ''}<button class="soft to-ai" id="toAI">让 AI 改</button><button class="soft" id="cancel">取消</button><button class="primary" id="save">保存</button></div>`;
  const ta = $('.editor'), look = $('#look'), changes = $('#changes');
  const show = on => {
    changes.hidden = !on; ta.hidden = on;
    if (on) changes.innerHTML = diff(file.content, ta.value); else fit(ta);
    $$('button', look).forEach(b => b.setAttribute('aria-pressed', Boolean(b.dataset.look) === on));
  };
  const changed = () => { editing.dirty = ta.value !== file.content; look.hidden = !editing.dirty; $('.edit-bar>span').hidden = editing.dirty; };
  const put = text => { ta.value = text; changed(); show(editing.dirty); };
  const toChange = () => ($('ins,del', changes) || sheet).scrollIntoView({block: 'center'});
  ta.value = file.content;
  show(false); ta.focus({preventScroll: true}); ta.setSelectionRange(0, 0); scrollTo(0, 0);
  ta.oninput = () => { changed(); fit(ta); talk.settle(); };
  $$('button', look).forEach(b => b.onclick = () => { show(Boolean(b.dataset.look)); if (!b.dataset.look) ta.focus({preventScroll: true}); });
  mentions(ta, () => f.rel_path);
  if ($('#tpl')) $('#tpl').onclick = () => { show(false); insertTemplate(ta, f.name.replace(/\.md$/, '')); };
  talk = companion({
    title: '让 AI 改',
    hello: f.category === 'mcp' ? '说说想怎么改，它会直接改左边的配置。' : '说说想怎么改，它会直接改左边的正文。满意再保存。',
    hints: {memory: ['精简一下，去掉重复', '看看有没有矛盾或过时的地方', '重写简介，说清什么时候该读'], skill: ['把步骤写得更清楚', '看看有没有漏掉的情况', '重写简介，说清什么时候该用']}[f.category] || [],
    context: () => ({document: ta.value, kind: f.category, refs: [...files, ...mcps].filter(x => x !== f).map(x => ({标题: x.title, 链接: relative(f.rel_path, x.rel_path)}))}),
    lock: on => { ta.readOnly = on; $('#save').disabled = on; if ($('#tpl')) $('#tpl').disabled = on; },
    apply: res => { if (!res.content) return; const before = ta.value; put(res.content); if (!narrow.matches) toChange(); return () => put(before); },
    see: toChange,
  });
  $('.side').replaceChildren(talk.el);
  $('#toAI').onclick = () => talk.focus();
  $('#cancel').onclick = () => { if (guard()) { editing = null; render(); } };
  const save = $('#save').onclick = async () => {
    if ($('#save').disabled) return;
    if (!editing.dirty) { editing = null; return render(); }
    $('#save').disabled = true;
    try {
      const res = await call('/api/file/save', {rel_path: f.rel_path, content: ta.value, sha256: file.sha256});
      editing = null; await refresh();
      undoable(usedBy(byRel[f.rel_path]).length ? '已保存，在用的工具也更新了' : '已保存', res.undo);
    } catch (e) { fail(e); if ($('#save')) $('#save').disabled = false; }
  };
  editing.save = save;
}

/* ---------- AI beside the text ---------- */
const WRITERS = {claude: 'Claude Code', codex: 'Codex', pi: 'Pi Coding Agent', grok: 'Grok Build'};
// context(): what the AI needs to see. apply(result): puts the change into the form and returns how to take it back.
function companion({title, hello, hints, context, lock, apply, see}) {
  const el = document.createElement('section');
  el.className = 'box talk';
  el.innerHTML = `<header><h2>${title}</h2><select aria-label="使用哪个 AI"></select></header>
    <div class="thread" aria-live="polite"><p class="none">${hello}</p><div class="hints">${hints.map(h => `<button type="button">${h}</button>`).join('')}</div></div>
    <form><textarea required maxlength="12000" rows="2" aria-label="告诉 AI 怎么改" placeholder="例如：第二条改得更具体"></textarea><footer><small>内容会发给所选的 AI</small><button class="primary">发送</button></footer></form>`;
  const writer = $('select', el), thread = $('.thread', el), ask = $('textarea', el), send = $('footer button', el);
  let messages = [], running = null, undo = null;
  const bubble = (text, cls) => { const p = document.createElement('p'); p.className = cls; p.textContent = text; thread.append(p); thread.scrollTop = thread.scrollHeight; return p; };
  const settle = () => { undo?.remove(); undo = null; };
  call('/api/intake/agents').then(have => {
    const last = localStorage.getItem('td-writer') || (localStorage.getItem('td-intake-agent') || '').split(':')[0];
    for (const [id, name] of Object.entries(WRITERS)) if (have[id]) writer.add(new Option(name, id));
    if (have[last]) writer.value = last;
    if (!writer.value) { writer.hidden = true; send.disabled = true; bubble('请先在本机安装并登录 Claude Code、Codex、Pi 或 Grok 的命令行工具。', 'error'); }
  }).catch(e => bubble(e.message, 'error'));
  writer.onchange = () => localStorage.setItem('td-writer', writer.value);
  ask.onkeydown = e => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); if (!running) send.click(); } };
  $$('.hints button', el).forEach(b => b.onclick = () => { if (running || !writer.value) return; ask.value = b.textContent; send.click(); });
  $('form', el).onsubmit = async e => {
    e.preventDefault();
    if (running) return running.abort();
    const content = ask.value.trim(), agent = writer.value;
    if (!content || !agent) return;
    const next = [...messages, {role: 'user', content}], mine = bubble(content, 'user'), reply = bubble('正在想…', 'wait'), job = running = new AbortController(), began = Date.now();
    const clock = setInterval(() => { reply.textContent = `正在想… ${Math.round((Date.now() - began) / 1000)} 秒`; }, 1000);
    ask.value = ''; ask.required = false; writer.disabled = true; send.textContent = '停止'; lock(true);
    let res, error;
    try { res = await call('/api/intake/analyze', {agent, options: store.get('td-intake-agent-options-' + agent) || {}, messages: next, ...context()}, job.signal); }
    catch (err) { error = err; }
    clearInterval(clock); running = null;
    if (!el.isConnected) return;
    ask.required = true; writer.disabled = false; send.textContent = '发送'; lock(false);
    if (error) {
      mine.remove(); ask.value = content;
      if (error.name === 'AbortError') reply.remove(); else { reply.className = 'error'; reply.textContent = error.message; }
    } else {
      messages = [...next, {role: 'assistant', content: res.reply}].slice(-20);
      reply.className = 'ai'; reply.textContent = res.reply;
      const back = apply(res);
      if (back) {
        settle();
        undo = document.createElement('div'); undo.className = 'after';
        undo.innerHTML = '<button type="button" class="plain to-ai">看改动</button><button type="button" class="plain">撤回这次修改</button>';
        const [show, revert] = undo.children;
        show.onclick = see;
        revert.onclick = () => { back(); settle(); bubble('已撤回', 'none'); };
        thread.append(undo);
      }
      thread.scrollTop = thread.scrollHeight;
    }
    ask.focus({preventScroll: true});
  };
  return {el, settle, stop: () => running?.abort(), focus: () => { el.scrollIntoView({block: 'nearest'}); ask.focus({preventScroll: true}); }};
}
// Browsers without field-sizing need the height set by hand.
const fit = ta => { if (!CSS.supports('field-sizing', 'content')) { const y = scrollY; ta.style.height = 'auto'; ta.style.height = ta.scrollHeight + 'px'; scrollTo(0, y); } };
function insertTemplate(ta, name) {
  const key = (name || 'my-mcp').replace(/[^A-Za-z0-9]+/g, '_').toUpperCase() + '_API_KEY';
  const spec = {name: name || 'my-mcp', command: 'npx', args: ['-y', '包名'], env: {[key]: '${' + key + '}'}};
  ta.setRangeText('\n```json\n' + JSON.stringify(spec, null, 2) + '\n```\n', ta.selectionStart, ta.selectionEnd, 'end');
  ta.dispatchEvent(new Event('input')); ta.focus();
}

/* ---------- @ references ---------- */
function closePicker() { $('#picker')?.remove(); }
function caretPoint(ta, pos) {
  const ghost = document.createElement('div'), cs = getComputedStyle(ta), r = ta.getBoundingClientRect();
  for (const p of ['font', 'lineHeight', 'letterSpacing', 'padding', 'width', 'boxSizing']) ghost.style[p] = cs[p];
  Object.assign(ghost.style, {position: 'absolute', visibility: 'hidden', whiteSpace: 'pre-wrap', overflowWrap: 'break-word'});
  ghost.textContent = ta.value.slice(0, pos);
  const mark = document.createElement('span'); mark.textContent = '@'; ghost.append(mark); document.body.append(ghost);
  const point = {x: r.left + scrollX + mark.offsetLeft, y: r.top + scrollY + mark.offsetTop + mark.offsetHeight - ta.scrollTop};
  ghost.remove();
  return point;
}
function relative(from, to) {
  const a = from.split('/').slice(0, -1), b = to.split('/');
  while (a.length && a[0] === b[0]) { a.shift(); b.shift(); }
  return '../'.repeat(a.length) + b.join('/');
}
function mentions(ta, where) {
  let start = -1, pick = 0, hits = [];
  const insert = f => {
    const path = relative(where(), f.rel_path), link = `[@${f.category === 'skill' ? f.id : f.title}](${/\s|[()]/.test(path) ? '<' + path + '>' : path})`;
    ta.setRangeText(link, start, ta.selectionStart, 'end');
    closePicker(); ta.focus(); ta.dispatchEvent(new Event('input'));
  };
  const draw = () => {
    closePicker();
    const m = /@([^\s@[\]()]*)$/.exec(ta.value.slice(0, ta.selectionStart));
    if (!m || (m.index && /[\w[]/.test(ta.value[m.index - 1]))) return;
    start = m.index;
    hits = [...files, ...mcps].filter(f => f.rel_path !== where() && (f.title + f.rel_path).toLowerCase().includes(m[1].toLowerCase())).slice(0, 8);
    if (!hits.length) return;
    pick = Math.min(pick, hits.length - 1);
    const box = document.createElement('div'), at = caretPoint(ta, start);
    box.id = 'picker'; box.setAttribute('role', 'listbox');
    box.innerHTML = hits.map((f, i) => `<button type="button" role="option" class="${f.tone}" aria-selected="${i === pick}"><i></i>${esc(f.title)}</button>`).join('');
    box.style.left = Math.min(at.x, innerWidth - 300) + 'px'; box.style.top = at.y + 4 + 'px';
    $$('button', box).forEach((b, i) => b.onmousedown = e => { e.preventDefault(); insert(hits[i]); });
    document.body.append(box);
  };
  ta.addEventListener('input', () => { pick = 0; draw(); });
  ta.addEventListener('blur', closePicker);
  ta.addEventListener('keydown', e => {
    if (!$('#picker') || e.isComposing) return;
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); pick = (pick + (e.key === 'ArrowDown' ? 1 : hits.length - 1)) % hits.length; draw(); }
    else if (e.key === 'Enter' || e.key === 'Tab') { e.preventDefault(); insert(hits[pick]); }
    else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); closePicker(); }
  });
}

/* ---------- create ---------- */
const blank = (kind = 'memory') => ({kind, folder: '', always: false, name: '', description: '', content: '', give: []});
let newForm = blank();
function renderNew(view, panel) {
  const f = newForm;
  editing = {dirty: Boolean(f.content || f.name)};
  if (f.folder && !readyFolders().includes(f.folder)) f.folder = '';
  const project = f.kind === 'project', places = readyFolders();
  const why = {project: '做同一类项目时共用的记忆和技能，放在一个文件夹里。平时的对话不会读到。', memory: '你的偏好、背景、经验和要求', skill: '一套可以反复使用的做事步骤', mcp: '外部工具的连接配置'};
  view.innerHTML = `<div class="doc editing"><form class="write ${f.always && f.kind === 'memory' ? 'always' : f.kind}">
    <div class="sheet">
      <div class="kinds">${project ? '<h2>新建项目文件夹</h2>' : (f.kind === 'mcp' ? ['mcp'] : ['memory', 'skill']).map(k => `<button type="button" class="${k}" data-k="${k}" aria-pressed="${f.kind === k}">${KINDS[k]}</button>`).join('')}</div>
      <p class="lead" style="margin-bottom:10px;font-size:14px">${why[f.kind]}</p>
      ${['memory', 'skill'].includes(f.kind) && places.length ? `<label class="place">存到<select id="place"><option value="">通用${KINDS[f.kind]}</option>${places.map(n => `<option ${n === f.folder ? 'selected' : ''}>${esc(n)}</option>`).join('')}</select></label>` : ''}
      ${f.kind === 'memory' && !f.folder ? `<div class="seg" style="width:fit-content;margin:0 0 14px"><button type="button" data-load="" aria-pressed="${!f.always}">用到再读</button><button type="button" data-load="1" aria-pressed="${f.always}">每次都带</button></div>` : ''}
      <input class="title" name="name" required maxlength="80" autocomplete="off" aria-label="名称" placeholder="${f.kind === 'skill' ? '名称，如 weekly-report' : project ? '文件夹名称，如 课程课件' : '名称'}" ${f.kind === 'skill' ? SLUG : ''}>
      <input class="desc" name="description" required autocomplete="off" aria-label="简介" placeholder="${f.kind === 'skill' ? '什么时候该用它？AI 靠这句话判断' : project ? '做什么项目时用？写上项目名，AI 判断得更准' : '什么情况下该读它？AI 靠这句话判断'}">
      <textarea class="editor" name="content" ${project ? '' : 'required'} aria-label="正文" placeholder="${project ? '这类项目共同的背景和约定，可以先空着' : '正文，输入 @ 引用其他内容'}"></textarea>
    </div>
    <div class="edit-bar">${f.kind !== 'mcp' && !f.folder && agents.length ? giveRow('给谁用', f.give) : '<span></span>'}${f.kind === 'mcp' ? '<button type="button" class="soft" id="tpl">插入配置模板</button>' : ''}<button type="button" class="soft to-ai" id="toAI">让 AI 写</button><button type="button" class="soft" id="cancel">取消</button><button class="primary" id="create">创建</button></div>
  </form><aside class="side"></aside></div>`;
  const form = $('form.write');
  for (const k of ['name', 'description', 'content']) {
    form.elements[k].value = f[k];
    form.elements[k].addEventListener('input', () => { f[k] = form.elements[k].value; editing.dirty = Boolean(f.name || f.description || f.content); talk.settle(); });
  }
  talk = panel || companion({
    title: '让 AI 帮我写',
    hello: '说说你的想法，它会把草稿填到左边，你可以接着改。',
    hints: ['先问我几个问题，再帮我写'],
    context: () => ({form: {...(newForm.kind === 'project' && {用途: '项目文件夹的说明。name 是这类项目的名称，description 写做什么项目时用，content 写这类项目共同的背景和约定'}), ...(newForm.folder && {用途: `只在「${newForm.folder}」这类项目里用的${KINDS[newForm.kind]}`}), kind: newForm.kind === 'project' ? 'memory' : newForm.kind === 'memory' && newForm.always ? 'rule' : newForm.kind, name: newForm.name, description: newForm.description, content: newForm.content}}),
    lock: on => $$('form.write :is(input,textarea,button)').forEach(x => { if (x.id !== 'cancel' && x.id !== 'toAI') x.disabled = on; }),
    apply: ({draft}) => {
      if (!draft) return;
      const before = {...newForm}, put = x => { newForm = {...newForm, ...x}; renderNew(view, talk); };
      const text = {name: draft.name, description: draft.description, content: draft.content};
      if (newForm.kind === 'project') put(text);
      else if (newForm.folder) put({...text, kind: draft.kind === 'skill' ? 'skill' : 'memory'});
      else put({...text, always: draft.kind === 'rule', kind: draft.kind === 'rule' ? 'memory' : draft.kind});
      return () => put({...before, give: newForm.give});
    },
    see: () => $('form.write').scrollIntoView(),
  });
  $('.side').append(talk.el);
  $('#toAI').onclick = () => talk.focus();
  const ta = form.elements.content;
  ta.addEventListener('input', () => fit(ta)); fit(ta);
  if ($('#place')) $('#place').onchange = e => { f.folder = e.target.value; renderNew(view, talk); };
  mentions(ta, () => project ? `projects/${f.name || 'x'}/${HEAD}` : `${f.folder ? 'projects/' + f.folder + (f.kind === 'skill' ? '/skills' : '') : FOLDERS[f.kind]}/${f.name || 'x'}${f.kind === 'skill' ? '/SKILL.md' : '.md'}`);
  $$('[data-k]').forEach(b => b.onclick = () => { f.kind = b.dataset.k; renderNew(view, talk); });
  bindGive(view, f.give);
  $$('[data-load]').forEach(b => b.onclick = () => { f.always = Boolean(b.dataset.load); renderNew(view, talk); });
  if ($('#tpl')) $('#tpl').onclick = () => insertTemplate(ta, f.name);
  $('#cancel').onclick = () => go('#/');
  form.onsubmit = async e => {
    e.preventDefault();
    $('#create').disabled = true;
    const {give, ...body} = f;
    try {
      const plan = await call('/api/create/preview', body);
      const res = await call('/api/create', {...body, version: plan.version});
      newForm = blank(); editing = null;
      let problem = '';
      if (give.length && !f.folder && f.kind !== 'mcp') {
        try { problem = (await call('/api/library/toggle', {rel_path: res.rel_path, agents: give, enable: true})).warnings.join('；'); } catch (err) { problem = '已创建，但没能给工具用：' + err.message; }
      }
      await load(); go(href(byRel[res.rel_path]));
      if (problem) toast(problem, {err: true});
      else if (plan.missing.length) toast(`已创建，有 ${plan.missing.length} 处引用找不到`);
      else undoable('已创建', res.undo);
    } catch (err) { fail(err); if ($('#create')) $('#create').disabled = false; }
  };
  if (f.ai) { delete f.ai; talk.focus(); } else if (!panel) form.elements.name.focus({preventScroll: true});
}

/* ---------- inbox ---------- */
function diff(before, after) {
  const a = before.trimEnd().split('\n'), b = after.trimEnd().split('\n'), t = Array.from({length: a.length + 1}, () => new Uint16Array(b.length + 1));
  for (let i = a.length; i--;) for (let j = b.length; j--;) t[i][j] = a[i] === b[j] ? t[i + 1][j + 1] + 1 : Math.max(t[i + 1][j], t[i][j + 1]);
  const out = [];
  let i = 0, j = 0;
  while (i < a.length || j < b.length) {
    if (i < a.length && j < b.length && a[i] === b[j]) { out.push(['', a[i++]]); j++; }
    else if (i < a.length && (j === b.length || t[i + 1][j] >= t[i][j + 1])) out.push(['del', a[i++]]);
    else out.push(['add', b[j++]]);
  }
  return out.map(([cls, line]) => cls === 'del' ? `<del>${esc(line) || ' '}</del>` : cls === 'add' ? `<ins>${esc(line) || ' '}</ins>` : `<span>${esc(line) || ' '}</span>`).join('');
}
function renderInbox(view) {
  const drafts = data.inbox;
  view.innerHTML = `<div class="inbox"><h1>收件箱</h1>
    ${drafts.length ? '<p class="hint">这些是 AI 建议记下来的内容，收下后才会生效。</p>' : '<div class="empty"><b>都处理完了</b>AI 在干活时发现值得记的东西，会放到这里等你确认</div>'}
    ${drafts.map((d, i) => {
      const at = byRel[d.target], name = esc(at?.title || d.target);
      return `<section class="sheet ${d.action === 'new' ? (d.always ? 'always' : d.kind) : at?.tone || ''}" data-i="${i}">
        <div class="card-top"><span class="tag">${d.action === 'new' ? `<span class="kinds">${['memory', 'skill'].map(k => `<button type="button" data-kind="${k}" aria-pressed="${d.kind === k}">${KINDS[k]}</button>`).join('')}</span>` : d.action === 'update' ? '补充「' + name + '」' : '改写「' + name + '」'}</span><small>${d.from ? esc(d.from) + ' · ' : ''}${esc(d.created_at)}</small></div>
        ${d.action === 'new' ? `<input class="title" name="title" maxlength="80" aria-label="名称" value="${esc(d.title)}"><input class="desc" name="note" aria-label="什么时候该读它" placeholder="什么情况下该读它？AI 靠这句话判断" value="${esc(d.note)}">`
            + (readyFolders().length ? `<label class="place">存到<select name="folder"><option value="">通用${KINDS[d.kind]}</option>${readyFolders().map(n => `<option ${n === d.folder ? 'selected' : ''}>${esc(n)}</option>`).join('')}</select></label>` : '')
          : `<h2>${esc(d.title)}</h2>${d.note ? `<p class="lead">${esc(d.note)}</p>` : ''}`}
        ${d.action === 'replace' && d.before ? `<div class="diff">${diff(d.before, d.content)}</div>` : `<textarea class="editor" name="content" aria-label="正文">${esc(d.content)}</textarea>`}
        ${d.problem ? `<p class="none" style="color:var(--bad)">${esc(d.problem)}</p>` : ''}
        <div class="draft-foot">${d.action === 'new' ? giveRow('给谁用', []) : ''}<button class="soft" data-drop>丢掉</button><button class="primary" data-accept ${d.problem ? 'disabled' : ''}>收下</button></div></section>`;
    }).join('')}</div>`;
  $$('[data-i]', view).forEach(el => {
    const d = drafts[el.dataset.i], give = [], busy = on => $$('button', el).forEach(b => { b.disabled = on; });
    // A new memory usually belongs wherever the others are already used.
    if (d.action === 'new') for (const b of $$('[data-give]', el)) if (files.some(f => use(f, b.dataset.give)?.mounted)) { give.push(b.dataset.give); b.classList.add('on'); b.setAttribute('aria-checked', true); }
    bindGive(el, give);
    const place = $('[name=folder]', el), row = $('.give', el);
    if (place && row) (place.onchange = () => { row.style.visibility = place.value ? 'hidden' : ''; })();
    // A skill needs an English name; keep the original title around in case of switching back.
    let kind = d.kind, title = $('[name=title]', el), names = {[d.kind]: d.title};
    $$('[data-kind]', el).forEach(b => b.onclick = () => {
      if (b.dataset.kind === kind) return;
      names[kind] = title.value; kind = b.dataset.kind; editing = {dirty: true};
      title.value = names[kind] ?? (kind === 'memory' || /^[a-z0-9]+(-[a-z0-9]+)*$/.test(title.value) ? title.value : '');
      title.placeholder = kind === 'skill' ? '技能的英文名，如 ' + SLUG_HINT : '名称';
      $$('[data-kind]', el).forEach(x => x.setAttribute('aria-pressed', x === b));
      if (place) place.options[0].text = '通用' + KINDS[kind];
      if (!title.value) title.focus();
    });
    $$('input,textarea', el).forEach(x => { x.oninput = () => { editing = {dirty: true}; if (x.tagName === 'TEXTAREA') fit(x); }; if (x.tagName === 'TEXTAREA') fit(x); });
    const done = async () => { editing = null; await load(); render(); };
    $('[data-drop]', el).onclick = async () => {
      busy(true);
      try { const res = await call('/api/inbox/drop', {id: d.id, sha256: d.sha256}); await done(); undoable(`已丢掉「${d.title}」`, res.undo); } catch (e) { fail(e); busy(false); }
    };
    $('[data-accept]', el).onclick = async () => {
      busy(true);
      const body = {id: d.id, sha256: d.sha256, kind};
      for (const k of ['title', 'note', 'content', 'folder']) if ($(`[name=${k}]`, el)) body[k] = $(`[name=${k}]`, el).value;
      try {
        const res = await call('/api/inbox/accept', body);
        let problem = '';
        if (give.length && !body.folder) try { problem = (await call('/api/library/toggle', {rel_path: res.rel_path, agents: give, enable: true})).warnings.join('；'); } catch (e) { problem = '已收下，但没能给工具用：' + e.message; }
        await done();
        problem ? toast(problem, {err: true}) : undoable(`已收下「${body.title || d.title}」`, res.undo);
      } catch (e) { fail(e); busy(false); }
    };
  });
}

/* ---------- graph ---------- */
function renderGraph(view) {
  // A project folder is one node; what its contents refer to counts as the folder's.
  const shown = files.filter(f => !f.folder || f.head), spot = rel => byRel[rel]?.folder ? headOf(byRel[rel])?.rel_path : rel;
  const saved = store.get('td-graph-pos') || {}, pos = {}, edges = [];
  const columns = [f => f.category === 'memory' && !f.always, f => f.always, f => f.category === 'skill'].map(pick => shown.filter(pick)).filter(c => c.length);
  const tall = Math.max(agents.length * 92, ...columns.map(c => c.length * 116));
  columns.forEach((c, x) => c.forEach((f, y) => { pos[f.rel_path] = [x * 300, (tall - c.length * 116) / 2 + y * 116]; }));
  agents.forEach((a, y) => { pos['@' + a.id] = [columns.length * 300 + 40, (tall - agents.length * 92) / 2 + y * 92]; });
  for (const id in pos) if (saved[id]) pos[id] = saved[id];
  for (const l of data.links) { const a = spot(l.from), b = spot(l.to); if (a !== b && pos[a] && pos[b] && !edges.some(e => e.a === a && e.b === b)) edges.push({a, b}); }
  for (const f of shown) for (const a of usedBy(f)) edges.push({a: f.rel_path, b: '@' + a.id, tool: a.id});

  view.innerHTML = `<div class="graph"><div class="world"><svg width="1" height="1"><defs><marker id="arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto"><path d="M1 1 8 5 1 9" stroke="context-stroke" stroke-width="1.8"/></marker></defs>
      ${edges.map(e => `<path class="edge ${e.tool ? 'use t-' + e.tool : ''}" ${e.tool ? '' : 'marker-end="url(#arrow)"'}/>`).join('')}</svg>
      ${shown.map(f => `<div class="node ${f.tone}" data-id="${esc(f.rel_path)}" tabindex="0" role="link"><small>${kindLabel(f)}${f.head ? ` · ${inFolder(f.folder).length} 份` : ''}</small><b>${esc(f.title)}</b></div>`).join('')}
      ${agents.map(a => { const n = shown.filter(f => use(f, a.id)?.mounted).length; return `<div class="node agent" data-id="@${a.id}" tabindex="0" role="link">${icon(a.id, n)}<span><b>${esc(a.name)}</b><small>${n ? '在用 ' + n + ' 项' : '还没用到内容'}</small></span></div>`; }).join('')}
    </div></div>
    <div class="graph-tools"><button data-zoom="-1" aria-label="缩小">−</button><button data-zoom="1" aria-label="放大">＋</button><button id="tidy">重新排列</button><span class="legend"><i></i>引用<i class="use"></i>在用</span></div>`;
  const area = $('.graph'), world = $('.world'), nodes = Object.fromEntries($$('.node', area).map(n => [n.dataset.id, n])), paths = $$('.edge', area);
  let cam = {x: 0, y: 0, z: 1};
  const move = () => { world.style.transform = `translate(${cam.x}px,${cam.y}px) scale(${cam.z})`; area.style.backgroundPosition = `${cam.x}px ${cam.y}px`; };
  const box = id => { const n = nodes[id], [x, y] = pos[id]; return {x, y, w: n.offsetWidth, h: n.offsetHeight}; };
  const place = () => {
    for (const id in nodes) { nodes[id].style.left = pos[id][0] + 'px'; nodes[id].style.top = pos[id][1] + 'px'; }
    edges.forEach((e, i) => {
      const a = box(e.a), b = box(e.b), twin = edges.some(o => o.a === e.b && o.b === e.a) ? (e.a < e.b ? -9 : 9) : 0;
      const ay = a.y + a.h / 2 + twin, by = b.y + b.h / 2 + twin;
      let d;
      if (Math.abs(a.x - b.x) < 120) { const x = Math.max(a.x + a.w, b.x + b.w), k = x + 56; d = `M${a.x + a.w} ${ay}C${k} ${ay} ${k} ${by} ${b.x + b.w + 3} ${by}`; }
      else { const r = b.x > a.x, x1 = r ? a.x + a.w : a.x, x2 = r ? b.x - 3 : b.x + b.w + 3, k = Math.max(44, Math.abs(x2 - x1) / 2) * (r ? 1 : -1); d = `M${x1} ${ay}C${x1 + k} ${ay} ${x2 - k} ${by} ${x2} ${by}`; }
      paths[i].setAttribute('d', d);
    });
  };
  const center = () => {
    const all = Object.keys(pos).map(box);
    if (!all.length) return;
    const x = Math.min(...all.map(b => b.x)), y = Math.min(...all.map(b => b.y)), w = Math.max(...all.map(b => b.x + b.w)) - x, h = Math.max(...all.map(b => b.y + b.h)) - y;
    // Stay readable on small screens or with many files; panning reaches the rest.
    cam.z = Math.max(.6, Math.min(1.15, (area.clientWidth - 64) / w, (area.clientHeight - 140) / h));
    cam.x = Math.max(24, (area.clientWidth - w * cam.z) / 2) - x * cam.z; cam.y = Math.max(24, (area.clientHeight - 50 - h * cam.z) / 2) - y * cam.z;
    move();
  };
  let pinned = '';
  const light = (id = pinned) => {
    area.classList.toggle('focus', Boolean(id));
    const hot = new Set([id]);
    edges.forEach((e, i) => { const on = e.a === id || e.b === id; paths[i].classList.toggle('hot', on); if (on) { hot.add(e.a); hot.add(e.b); } });
    for (const n in nodes) nodes[n].classList.toggle('hot', hot.has(n));
  };
  const zoom = (k, x = area.clientWidth / 2, y = area.clientHeight / 2) => { const z = Math.min(2, Math.max(.25, cam.z * k)); cam.x = x - (x - cam.x) * z / cam.z; cam.y = y - (y - cam.y) * z / cam.z; cam.z = z; move(); };
  const open = id => { if (id[0] === '@') light(pinned = id); else go(href(byRel[id])); };
  place(); center();
  const first = spot(store.get('td-graph-focus')); localStorage.removeItem('td-graph-focus');
  if (nodes[first]) light(pinned = first);

  let held = null;
  area.onpointerdown = e => {
    if (e.button) return;
    const node = e.target.closest('.node');
    held = {id: node?.dataset.id, x: e.clientX, y: e.clientY, from: node ? [...pos[node.dataset.id]] : [cam.x, cam.y], moved: false};
    area.setPointerCapture(e.pointerId);
  };
  area.onpointermove = e => {
    if (!held) return;
    const dx = e.clientX - held.x, dy = e.clientY - held.y;
    if (!held.moved && Math.hypot(dx, dy) < 5) return;
    held.moved = true; area.classList.add('drag');
    if (held.id) { pos[held.id] = [held.from[0] + dx / cam.z, held.from[1] + dy / cam.z]; place(); }
    else { cam.x = held.from[0] + dx; cam.y = held.from[1] + dy; move(); }
  };
  area.onpointerup = () => {
    const h = held; held = null; area.classList.remove('drag');
    if (!h) return;
    if (h.moved && h.id) store.set('td-graph-pos', {...store.get('td-graph-pos'), [h.id]: pos[h.id]});
    else if (!h.moved) h.id ? open(h.id) : light(pinned = '');
  };
  area.onpointercancel = () => { held = null; area.classList.remove('drag'); };
  area.onwheel = e => {
    e.preventDefault();
    if (e.ctrlKey || e.metaKey) { const r = area.getBoundingClientRect(); zoom(Math.exp(-e.deltaY / 130), e.clientX - r.left, e.clientY - r.top); }
    else { cam.x -= e.deltaX; cam.y -= e.deltaY; move(); }
  };
  for (const id in nodes) {
    nodes[id].onpointerenter = () => { if (!held) light(id); };
    nodes[id].onpointerleave = () => { if (!held) light(); };
    nodes[id].onfocus = () => { if (nodes[id].matches(':focus-visible')) light(id); };
    nodes[id].onkeydown = e => { if (e.key === 'Enter') open(id); };
  }
  $$('[data-zoom]').forEach(b => b.onclick = () => zoom(b.dataset.zoom > 0 ? 1.25 : .8));
  $('#tidy').onclick = () => { localStorage.removeItem('td-graph-pos'); render(); };
}

/* ---------- settings ---------- */
async function renderSettings(view) {
  const lib = data.library, theme = localStorage.getItem('td-theme') || 'auto', home = s => s.replace(/^\/(Users|home)\/[^/]+/, '~');
  const ignored = store.get('td-ignored') || [], foundMcps = lib.discovered.mcps;
  view.innerHTML = `<div class="settings"><h1>设置</h1>
    <section class="box"><div class="row"><span>外观</span><div class="seg">${[['auto', '跟随系统'], ['light', '浅色'], ['dark', '深色']].map(([k, t]) => `<button data-theme-pick="${k}" aria-pressed="${theme === k}">${t}</button>`).join('')}</div></div>
      <button class="row" role="switch" id="router" aria-checked="${lib.router.enabled}"><span>技能用到再读<small>技能很多时打开。工具平时只带一份目录，用到哪个再读哪个，更省上下文</small></span><span class="switch"></span></button></section>
    <section class="box"><h2>AI 工具<button class="plain" id="rescan">重新扫描</button></h2>
      ${agents.map(a => `<div class="row">${icon(a.id, true)}<span>${esc(a.name)}<small><code>${esc(home(a.rule_path))}</code></small></span></div>`).join('') || '<p>没有检测到支持的工具</p>'}
      ${ignored.length ? `<button class="plain" id="unignore">恢复 ${ignored.length} 个忽略的发现</button>` : ''}</section>
    <section class="box"><h2>MCP<button class="plain" id="addMcp">添加</button></h2>
      ${mcps.map(f => `<div class="row"><a href="${esc(href(f))}">${esc(f.title)}</a>${canUse(f) ? agents.map(a => toolButton(f, a)).join('') : '<small>还没有配置</small>'}</div>`).join('')}
      ${foundMcps.map(d => `<div class="row"><span>${esc(d.name)}<small>在 ${esc(d.agents.map(x => agents.find(a => a.id === x)?.name || x).join('、'))} 里发现</small></span><button class="plain" data-take="${esc('mcp:' + d.id)}">收进来</button></div>`).join('')}
      ${mcps.length || foundMcps.length ? '' : '<p class="none">还没有 MCP</p>'}</section>
    <section class="box"><h2>密钥</h2><p>给 MCP 用的密钥，只存在本机的 .env 里，不会进 Git。</p>
      ${lib.env_vars.map(v => `<div class="row"><span><code>${esc(v.name)}</code><small>${v.in_dotenv ? '已保存' : v.in_environ ? '来自系统环境' : '还没填写'}</small></span><button class="plain" data-fill="${esc(v.name)}">${v.in_dotenv ? '更换' : '填写'}</button>${v.in_dotenv ? `<button class="plain bad" data-drop="${esc(v.name)}">移除</button>` : ''}</div>`).join('')}
      <form class="key-form"><input class="field" name="key" required pattern="[A-Za-z_][A-Za-z0-9_]*" title="字母、数字和下划线" placeholder="名称，如 GITHUB_TOKEN" aria-label="密钥名称" autocomplete="off"><input class="field" name="value" type="password" required placeholder="密钥" aria-label="密钥" autocomplete="new-password"><button class="soft">保存</button></form></section>
    <section class="box"><h2>备份</h2><p>每次改动工具配置前都会自动备份一份。</p><div id="backups"></div></section>
    <section class="box"><h2>改动记录</h2><div id="logs"></div></section></div>`;

  $$('[data-theme-pick]').forEach(b => b.onclick = () => { b.dataset.themePick === 'auto' ? localStorage.removeItem('td-theme') : localStorage.setItem('td-theme', b.dataset.themePick); paint(); render(); });
  $('#router').onclick = async e => { const on = e.currentTarget.getAttribute('aria-checked') !== 'true'; try { const r = await call('/api/library/router', {enabled: on, name: lib.router.name}); await refresh(); if (r.warnings.length) toast(r.warnings.join('；'), {err: true}); } catch (x) { fail(x); } };
  $('#rescan').onclick = async () => { await refresh(); document.dispatchEvent(new Event('td-rescan')); toast(`找到 ${agents.length} 个工具`); };
  if ($('#unignore')) $('#unignore').onclick = () => { localStorage.removeItem('td-ignored'); render(); };
  bindConnect(view); bindTake(view);
  $('#addMcp').onclick = () => { newForm = blank('mcp'); go('#/new'); };
  const form = $('.key-form'), setKey = async (key, value, done) => { try { await call('/api/library/env', {key, value}); await refresh(); toast(done); } catch (e) { fail(e); } };
  form.onsubmit = e => { e.preventDefault(); setKey(form.key.value.trim(), form.value.value.trim(), '已保存'); };
  $$('[data-fill]').forEach(b => b.onclick = () => { form.key.value = b.dataset.fill; form.value.focus(); });
  $$('[data-drop]').forEach(b => b.onclick = () => { if (confirm(`移除 ${b.dataset.drop}？移除后需要重新填写。`)) setKey(b.dataset.drop, '', '已移除'); });

  const more = (rows, n) => rows.slice(0, n).join('') + (rows.length > n ? `<details><summary>再看 ${rows.length - n} 条</summary>${rows.slice(n).join('')}</details>` : '');
  try {
    const [{backups}, {logs}] = await Promise.all([call('/api/library/backups'), call('/api/logs?limit=60')]);
    if (!$('#backups')) return;
    $('#backups').innerHTML = more(backups.map(b => `<div class="row"><span>${esc(agents.find(a => a.id === b.agent_id)?.name || b.agent_id)}<small>${esc(b.created_at.slice(0, 16))} · ${esc(b.reason)}</small></span><button class="plain" data-restore="${b.id}">恢复</button></div>`), 4) || '<p class="none">还没有备份</p>';
    $('#logs').innerHTML = more(logs.map(l => `<p class="log">${esc((byRel[l.target]?.title || home(l.target)) + '：' + l.summary)}<small>${esc(l.created_at.slice(0, 16))}</small></p>`), 5) || '<p class="none">还没有记录</p>';
    $$('[data-restore]').forEach(b => b.onclick = async () => {
      const k = backups.find(x => x.id === Number(b.dataset.restore));
      if (!confirm(`把 ${home(k.target_path)} 恢复到 ${k.created_at}？之后的改动会被覆盖（当前内容会先备份）。`)) return;
      try { await call('/api/library/backups/restore', {id: k.id}); await refresh(); toast('已恢复'); } catch (e) { fail(e); }
    });
  } catch (e) { fail(e); }
}

/* ---------- shell ---------- */
const dark = matchMedia('(prefers-color-scheme:dark)');
const paint = () => { document.documentElement.dataset.theme = localStorage.getItem('td-theme') || (dark.matches ? 'dark' : 'light'); };
dark.addEventListener('change', paint);
const menu = $('#newMenu'), newBtn = $('#newBtn');
const showMenu = on => { menu.hidden = !on; newBtn.setAttribute('aria-expanded', on); };
newBtn.onclick = e => { e.stopPropagation(); showMenu(menu.hidden); if (!menu.hidden) $('button', menu).focus({focusVisible: false}); };
document.addEventListener('click', () => showMenu(false));
const createFolder = (name = '') => { if (!guard()) return; editing = null; newForm = {...blank('project'), name, give: agents.filter(a => files.some(f => f.category === 'memory' && use(f, a.id)?.mounted)).map(a => a.id)}; go('#/new'); };
const create = ai => { if (!guard()) return; editing = null; newForm = {...blank(), ...(ai && {ai})}; go('#/new'); };
$('#newAI').onclick = () => create(true);
$('#newManual').onclick = () => create();
$('#tdImport').onArchived = async (res, message) => { query = search.value = ''; await load(); if (!editing) go(/SKILL\.md$/.test(res.rel_path) ? href(byRel[res.rel_path]) : '#/'); undoable(message, res.undo); };
const search = $('#search');
search.oninput = () => { query = search.value; renderRack(); };
search.onkeydown = e => { if (e.key === 'Enter' && !e.isComposing) $('#list .item a')?.click(); else if (e.key === 'Escape' && query) { e.stopPropagation(); query = search.value = ''; renderRack(); } };
addEventListener('keydown', e => {
  const cmd = e.metaKey || e.ctrlKey;
  if (cmd && e.key.toLowerCase() === 'k') { e.preventDefault(); search.focus(); search.select(); }
  else if (cmd && e.key.toLowerCase() === 's' && editing) { e.preventDefault(); editing.save ? editing.save() : $('form.write')?.requestSubmit(); }
  else if (e.key === 'Escape') {
    if (!menu.hidden) { showMenu(false); newBtn.focus(); }
    else if (!$('dialog[open]') && !editing && ['settings', 'inbox', 'graph'].includes(route[0])) go('#/');
  }
});
// Pick up edits made outside the workbench when coming back to it.
document.addEventListener('visibilitychange', () => { if (!document.hidden && data && !editing && !$('dialog[open]') && route[0] !== 'graph' && route[0] !== 'settings' && route[0] !== 'inbox') refresh().catch(() => {}); });
load().then(render).catch(e => { $('#view').innerHTML = `<div class="empty"><b>连不上工作台服务</b>${esc(e.message)}</div>`; });
})();
