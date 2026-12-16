


'use strict';
const fs = require('fs');
const vm = require('vm');

function matchPart(el, part) {
  if (part.startsWith('#')) return el?.id === part.slice(1);
  const m = part.match(/^([a-z]*)((?:\.[\w-]+)*)$/i);
  if (!m || !el || !el.tagName) return false;
  if (m[1] && el.tagName !== m[1].toUpperCase()) return false;
  return m[2].split('.').filter(Boolean).every(c => el.classList.contains(c));
}

class Element {
  constructor(tag) {
    this.tagName = tag.toUpperCase(); this.children = []; this.parentNode = null; this.attrs = {};
    this.listeners = {}; this.style = {}; this.textContent = ''; this.id = ''; this._cls = new Set();
    const self = this;
    this.classList = {
      add: (...c) => c.forEach(x => self._cls.add(x)), remove: (...c) => c.forEach(x => self._cls.delete(x)),
      contains: c => self._cls.has(c), toggle: (c, on) => { if (on === undefined ? !self._cls.has(c) : on) self._cls.add(c); else self._cls.delete(c) },
    };
  }
  get className() { return [...this._cls].join(' ') }
  set className(v) { this._cls = new Set(String(v).split(/\s+/).filter(Boolean)) }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null }
  setAttribute(k, v) { this.attrs[k] = String(v) }
  hasAttribute(k) { return k in this.attrs }
  removeAttribute(k) { delete this.attrs[k] }
  appendChild(c) { if (c.parentNode) c.remove(); c.parentNode = this; this.children.push(c); return c }
  remove() { const p = this.parentNode; if (p) { p.children = p.children.filter(x => x !== this); this.parentNode = null } }
  contains(x) { for (; x; x = x.parentNode) if (x === this) return true; return false }
  addEventListener(t, f) { (this.listeners[t] = this.listeners[t] || []).push(f) }
  removeEventListener(t, f) { this.listeners[t] = (this.listeners[t] || []).filter(x => x !== f) }
  closest(sel) {
    const parts = sel.trim().split(/\s+/);
    for (let el = this; el && el.tagName; el = el.parentNode) {
      if (!matchPart(el, parts[parts.length - 1])) continue;
      if (parts.length === 1) return el;
      for (let a = el.parentNode; a && a.tagName; a = a.parentNode) if (matchPart(a, parts[0])) return el;
    }
    return null;
  }
  querySelector(sel) {
    if (sel.startsWith('#') && !sel.includes(' ')) return walk(this, e => e !== this && e.id === sel.slice(1));
    if (sel === '[data-ask-closed]') return walk(this, e => e.hasAttribute('data-ask-closed'));

    if (!/^([a-z]+|[a-z]*(\.[\w-]+)+)$/i.test(sel)) return null;
    return walk(this, e => e !== this && matchPart(e, sel));
  }
  insertBefore(c, ref) {
    if (!ref) return this.appendChild(c);
    if (c.parentNode) c.remove();
    c.parentNode = this; this.children.splice(this.children.indexOf(ref), 0, c); return c;
  }
  replaceChild(c, old) { this.insertBefore(c, old); old.remove(); return old }
  get firstChild() { return this.children[0] || null }
  get nextSibling() { const p = this.parentNode; return p ? p.children[p.children.indexOf(this) + 1] || null : null }
  get previousElementSibling() { const p = this.parentNode; return p ? p.children[p.children.indexOf(this) - 1] || null : null }
  querySelectorAll(sel) {   // a bare tag name, 'scope tag' (e.g. 'main input'), or a comma list of those; else nothing
    const out = new Set();
    for (const part of sel.split(',').map(x => x.trim())) {
      const m = part.match(/^(?:([a-z]+) )?([a-z]+)$/i); if (!m) continue;
      const tag = m[2].toUpperCase(), scope = m[1] && m[1].toUpperCase();
      (function rec(e, inside) { for (const c of e.children) { if (c.tagName === tag && (!scope || inside)) out.add(c); rec(c, inside || c.tagName === scope) } })(this, false);
    }
    return [...out];
  }
  focus() {} blur() {} reset() {}
  scrollIntoView() { this.scrolled = true }
  getBoundingClientRect() { const top = this.top === undefined ? 100 : this.top; return { top, height: 40, bottom: top + 40 } }
  set innerHTML(h) { this._html = h; this.children = [] }
  get innerHTML() { return this._html || '' }
  get offsetHeight() { return 10 }
}

function el(tag, cls, parent, attrs) {
  const x = new Element(tag); if (cls) x.className = cls; Object.assign(x.attrs, attrs || {}); if (parent) parent.appendChild(x); return x;
}
function makeStrip(id, leftMs) {
  const st = el('li', 'strip', null, { 'data-strip': id, 'data-left-ms': String(leftMs), 'data-row': 'aROW', 'data-ask-row': 'aASK' });
  const bar = el('div', 'sbar', st);
  el('span', 'scheck', bar);
  const tg = el('button', 'stoggle', bar); el('span', 'stitle', tg).textContent = 'Pick'; el('span', 'sstate', tg).textContent = 'Answered: B';
  st.attrs['data-undo-ms'] = '10000';
  const undo = el('form', 'sundo', bar, { action: '/undo' }); el('span', 'sfill', el('button', 'secondary', undo)); undo.children[0].appendChild(new Element('span')).textContent = 'Undo';
  const wait = el('form', 'swait', bar, { action: '/retract' }); wait.hidden = true; el('button', 'secondary', wait).textContent = 'Wait, no';
  const more = el('div', 'smore', st); more.hidden = true;
  return st;
}

function walk(el, f) { if (f(el)) return el; for (const c of el.children) { const r = walk(c, f); if (r) return r } return null }

const [appPath, scenario] = process.argv.slice(2);
const out = { scrolls: [], reloads: 0, navigations: [], opened: [], fetches: 0 };
const timers = [], intervals = [];
let fetchImpl = () => new Promise(() => {});

const served = { build: 'b1', main: true };
const body = new Element('body');
body.setAttribute('data-build', 'b1');
body.setAttribute('data-version', 'v1');
const main = body.appendChild(new Element('main'));
const docListeners = {};
const standaloneTap = ['standaloneReviewTap', 'receiptPage'].includes(scenario);
const itemURL = '/item/0123456789abcdef';
let itemDialog, itemBox, itemPage, onStream = {};
if (['queueCrossTab', 'liveQueueDraft', 'liveWaitsForTap', 'buildWaitsForDraft', 'markFetch'].includes(scenario))
  body.setAttribute('data-events', '/events?token=test');
if (standaloneTap) {
  body.classList.add('flowpage');
  itemPage = el('div', 'sheetpage', main);
  itemPage.dataset = {askItem: '0123456789abcdef'};
  Object.defineProperty(itemPage, 'textContent', {set() { for (const child of itemPage.children.slice()) child.remove() }});
  itemPage.appendChild(askFragment('ASK REVIEW'));
}
if (scenario === 'flowOwnAnswer') body.classList.add('flowpage');
if (['queueCrossTab', 'markFetch', 'receiptScroll', 'flowOwnAnswer'].includes(scenario)) {
  itemDialog = el('dialog', '', body); itemDialog.id = 'fsheet';
  itemBox = el('div', 'fs-body', itemDialog);
  itemBox.querySelectorAll = sel => ['textarea[id],input[type=file][id]', '.fs-body textarea,.fs-body input[type=file]'].includes(sel)
    ? itemBox.children.flatMap(a => a.children.flatMap(f => f.children)).filter(x => x.id)
    : Element.prototype.querySelectorAll.call(itemBox, sel);
  itemDialog.querySelectorAll = sel => sel.startsWith('.fs-body') ? itemBox.querySelectorAll(sel)
    : Element.prototype.querySelectorAll.call(itemDialog, sel);
  Object.defineProperty(itemBox, 'textContent', {set() { for (const child of itemBox.children.slice()) child.remove() }});
  el('button', 'fs-close', itemDialog); el('button', 'fs-back', itemDialog);
  itemDialog.showModal = () => { itemDialog.open = true };
  itemDialog.close = () => { itemDialog.open = false; for (const fn of itemDialog.listeners.close || []) fn({target: itemDialog}) };
}
let receiptTop = 100;   // where the next receipt's strip is drawn (viewport y)
function askFragment(html) {
  const a = el('article', 'sheet');
  if (html.includes('STRIP')) {   // his receipt, as the item's sheet draws it: ul.rows > li.strip (portal.render_strip)
    const st = makeStrip('a'.repeat(24), 10000); st.top = receiptTop; el('ul', 'rows', a).appendChild(st);
    return a;
  }
  if (html.includes('data-ask-closed')) {
    el('p', 'snote', a, {'data-ask-closed': ''}).textContent = 'Acknowledged';
    el('button', '', el('form', '', a, {action: '/undo'}));
    return a;
  }
  const review = html.includes('REVIEW') || html.includes('NEXT');
  const f = el('form', review ? 'ranswer' : 'answer', a, {action: '/answer'});
  if (review) f.fields = [['item', html.includes('NEXT') ? 'A2' : 'D1'], ['choice', 'confirm']];
  f.closest = sel => sel === '#fsheet' && itemDialog?.contains(f) ? itemDialog : Element.prototype.closest.call(f, sel);
  el('button', '', f);
  Object.assign(el('textarea', '', f), {id: 'r-1', value: '', defaultValue: ''});
  Object.assign(el('input', '', f), {id: 'f-1', type: 'file', files: []});
  if (!review && !html.includes('LOWERED')) {
    for (const action of ['/ack', '/lower']) {
      const form = el('form', 'mark', a, {action});
      form.fields = [['ask', 'example:/desk:test-ask']];
      el('button', '', form);
    }
  }
  return a;
}
const document = {
  body, title: 'HQ', visibilityState: 'visible', activeElement: body, documentElement: new Element('html'),
  createElement: t => new Element(t),
  getElementById: id => walk(body, e => e.id === id),
  querySelector: s => (s === 'main' ? main : s === '.sheetpage' ? itemPage :
    s.includes('dialog[open]') && itemDialog?.open ? itemDialog : null),
  dispatchEvent: e => (docListeners[e.type] || []).forEach(f => f(e)),

  querySelectorAll: s => body.querySelectorAll(s),
  addEventListener: (t, f) => (docListeners[t] = docListeners[t] || []).push(f),
  removeEventListener: (t, f) => { docListeners[t] = (docListeners[t] || []).filter(x => x !== f) },
  contains: x => body.contains(x),
};
function storage() { const m = {}; return { getItem: k => (k in m ? m[k] : null), setItem: (k, v) => { m[k] = String(v) }, removeItem: k => { delete m[k] } } }
const ctx = {
  document, console,
  location: {
    pathname: standaloneTap ? itemURL : '/', search: '', reload: () => { out.reloads++ },
    replace: u => out.navigations.push(u), assign: u => out.navigations.push(u),
  },
  history: { replaceState: () => {}, pushState: () => {} },
  navigator: { userAgent: 'iPhone', onLine: true, standalone: true },
  sessionStorage: storage(), localStorage: storage(),
  setTimeout: (f, ms) => { timers.push({ f, ms: ms || 0 }); return timers.length },
  clearTimeout: id => { if (timers[id - 1]) timers[id - 1].f = null },
  setInterval: f => intervals.push(f), clearInterval: id => { if (id) intervals[id - 1] = null },
  requestAnimationFrame: f => f(),
  matchMedia: () => ({ matches: false }),
  innerHeight: 800, scrollY: 1000, scrollTo: o => out.scrolls.push(o),
  getComputedStyle: () => ({ scrollMarginTop: '71px' }),   // a 59 px status band, plus 12
  CustomEvent: class { constructor(type, opts) { this.type = type; this.detail = opts?.detail } },
  EventSource: function () { this.addEventListener = (k, f) => { onStream[k] = f } }, FormData: function (form) { this.fields = (form.fields || []).slice();
    this.append = (k, v) => this.fields.push([k, v]);
    this[Symbol.iterator] = () => this.fields[Symbol.iterator]();
  }, URLSearchParams,
  AbortController,
  confirm: m => { out.confirms = (out.confirms || []).concat(m); return !!ctx.confirmAnswer },
  DOMParser: function () {
    this.parseFromString = h => {
      if (h.startsWith('ASK')) return {querySelector: s => s === 'article.sheet' ? askFragment(h) : null};
      const b = new Element('body'); b.setAttribute('data-build', served.build);
      if (served.version) b.setAttribute('data-version', served.version);
      const m = new Element('main'); m.appendChild(new Element('div')).innerHTML = h;
      if (served.fill) served.fill(m);
      return { title: 'HQ', body: b, querySelector: s => (s === 'main' && served.main ? m : null) };
    };
  },
  fetch: (u, o) => { out.fetches++; return fetchImpl(u, o) },
  open: u => { out.opened.push(u); return null },
  Date, JSON, Math, parseInt, String, Array, Promise, Error,
};
ctx.window = ctx;
const winListeners = {};
ctx.addEventListener = (t, f) => (winListeners[t] = winListeners[t] || []).push(f);
if (scenario === 'reloadKeepsOpen') {   // he had Answered open, then the page reloaded; the server draws it shut
  ctx.sessionStorage.setItem('hq-was', JSON.stringify({at: '/', open: {answered: true}}));
  const d = el('details', 'sec', main); d.id = 'answered'; d.open = false;
}
vm.createContext(ctx);

vm.runInContext(fs.readFileSync(require('path').join(__dirname, '..', 'static', 'sheet.js'), 'utf8'), ctx, { filename: 'sheet.js' });
vm.runInContext(fs.readFileSync(appPath, 'utf8'), ctx, { filename: 'app.js' });

function click(target) {
  const ev = { target, defaultPrevented: false, preventDefault() { this.defaultPrevented = true } };
  for (const el of (function* () { for (let x = target; x && x.tagName; x = x.parentNode) yield x })())
    for (const f of el.listeners.click || []) f(ev);
  for (const f of docListeners.click || []) f(ev);
  return ev;
}
const settle = () => new Promise(r => setImmediate(r));
async function runTimers(upTo) {
  for (const t of timers.slice()) if (t.f && t.ms <= upTo) { const f = t.f; t.f = null; f() }
  await settle(); await settle();
}
const noteButton = () => document.getElementById('live-note');
const tick = () => intervals.forEach(f => f && f());   // one round of every running setInterval
const typing = () => { document.activeElement = new Element('textarea') };
const idle = () => { document.activeElement = body };

function answered(leftMs) {
  const g = main.appendChild(new Element('details')); g.id = 'g2';
  const ul = g.appendChild(new Element('ul'));
  const prev = ul.appendChild(new Element('li')); prev.id = 'aPREV'; prev.className = 'row';
  const li = ul.appendChild(new Element('li')); li.id = 'aASK'; li.className = 'row';
  const form = li.appendChild(new Element('form')); form.setAttribute('action', '/answer');
  const st = makeStrip('a'.repeat(24), leftMs);
  ctx.fromHTML = () => st;
  ctx.done(form, '/answer', { ok: true, kind: 'answered', id: 'a'.repeat(24), strip: '<li>', undo_left_ms: leftMs });
  return { g, ul, prev, li, st };
}
const phase = st => ({ undo: !!st.querySelector('form.sundo'), wait: !!st.querySelector('form.swait') && !st.querySelector('form.swait').hidden,
                       state: st.querySelector('.sstate').textContent, gone: st.classList.contains('gone') });

function question() {
  const g = el('details', 'grp', main); g.id = 'g2';
  const li = el('li', 'row', el('ul', 'rows', g)); li.id = 'aQ';
  const ask = el('details', 'ask', li), form = el('form', 'answer', ask), more = el('details', 'reply', form);
  const t = el('textarea', '', more); t.id = 'r-aQ'; t.value = ''; t.defaultValue = '';
  return { g, li, ask, form, more, t };
}
const fire = (t, type) => { for (const f of docListeners[type] || []) f({ target: t, preventDefault() {} }) };
const online = () => { ctx.navigator.onLine = true; for (const f of winListeners.online || []) f({}) };
const ok = () => Promise.resolve({ ok: true, text: () => Promise.resolve('<p>new</p>') });

async function outOfOrder(start, first, second) {
  const held = []; fetchImpl = () => new Promise(r => held.push(r));
  start(); start();
  const answer = t => ({ ok: true, status: 200, text: () => Promise.resolve(t) });
  held[1](answer(second)); await settle(); await settle();
  held[0](answer(first)); await settle(); await settle();
}
const scenarios = {
  async liveQueueDraft() {
    const q = question();
    let reply;
    fetchImpl = () => new Promise(r => { reply = r });
    onStream.changed({data: 'v1'});
    out.currentVersionFetched = out.fetches;
    onStream.changed({data: 'v2'});
    q.t.value = 'typed while the new page was in flight';
    q.t.defaultValue = '';
    reply({ok: true, text: async () => '<p>New Queue</p>'});
    await settle();
    out.held = main.contains(q.t) && q.t.value === 'typed while the new page was in flight';
    q.t.value = '';
    tick();
    reply({ok: true, text: async () => '<p>New Queue</p>'});
    await settle();
    out.applied = main.children.some(c => c.innerHTML === '<p>New Queue</p>');
  },


  async liveWaitsForTap() {
    const q = question(); q.g.open = true; q.ask.id = 'ask-aQ'; q.ask.open = true; q.more.id = 'more-aQ'; q.more.open = true;
    const shut = el('details', 'sec', main); shut.id = 'answered'; shut.open = false;
    const old = main.children.slice();
    served.version = 'v2';
    served.fill = m => { for (const id of ['g2', 'ask-aQ', 'more-aQ']) { const d = el('details', '', m); d.id = id; d.open = false }
      const a = el('details', 'sec', m); a.id = 'answered'; a.open = true;
      const t = el('textarea', '', walk(m, e => e.id === 'more-aQ')); t.id = 'r-aQ'; t.value = ''; t.defaultValue = '' };
    fetchImpl = ok;
    onStream.changed({data: 'v2'}); await settle(); await settle();
    const b = noteButton();
    out.afterEvent = { swapped: main.children.some(c => !old.includes(c)), icon: !!b && !b.classList.contains('off') && !b.classList.contains('build'),
                       label: b && b.querySelector('.ntxt').textContent };
    for (let i = 0; i < 3; i++) tick(); await runTimers(60000);
    out.afterWait = main.children.some(c => !old.includes(c));
    q.t.value = 'my half-written reply'; q.t.defaultValue = '';
    document.activeElement = body;   // he typed, then put the phone down: the text still holds the swap
    click(noteButton()); await settle(); await settle();
    out.tapWhileTyped = { swapped: main.children.some(c => !old.includes(c)), text: q.t.value, inPage: main.contains(q.t) };
    q.t.value = ''; tick(); await settle(); await settle();
    const got = id => walk(main, e => e.id === id);
    out.tapApplied = main.children.some(c => !old.includes(c));
    out.open = Object.fromEntries(['g2', 'ask-aQ', 'more-aQ', 'answered'].map(id => [id, !!(got(id) && got(id).open)]));
  },
  async reloadKeepsOpen() {
    out.answeredOpen = walk(main, e => e.id === 'answered').open;
    out.left = ctx.sessionStorage.getItem('hq-was');
    for (const f of winListeners.pagehide || []) f({});
    out.saved = JSON.parse(ctx.sessionStorage.getItem('hq-was'));
  },
  async buildWaitsForDraft() {
    const q = question();
    q.t.value = 'unsent reply';
    const file = el('input', '', q.form);
    file.type = 'file'; file.files = [{name: 'picture.png'}];
    fetchImpl = ok;
    onStream.build({data: 'b2'});
    tick(); await settle();
    out.whileTyping = [out.reloads, q.t.value, file.files.length];
    q.t.value = ''; tick(); await settle();
    out.whilePicked = out.reloads;
    file.files = []; tick(); await settle(); await settle();
  },
  async markFetch() {
    const paths = [];
    let stage = 'OPEN';
    fetchImpl = async (url, opts) => {
      if (opts?.method === 'POST') {
        paths.push([url, opts.body.get('ask'), opts.headers.Accept]);
        stage = url === '/lower' ? 'LOWERED' : '<p class="snote" data-ask-closed>';
        return {ok: true, status: 200, headers: {get: () => 'application/json'}, json: async () => ({ok: true})};
      }
      return {ok: true, text: async () => url.startsWith(itemURL) ? 'ASK ' + stage : '<p>Queue</p>'};
    };
    const link = el('a', '', main, {'data-sheet': 'ask=0123456789abcdef'});
    link.closest = selector => selector === 'a[data-sheet]' ? link : null;
    for (const path of ['/lower', '/ack']) {
      stage = 'OPEN';
      click(link); await settle();
      const form = itemBox.querySelectorAll('form').find(f => f.getAttribute('action') === path);
      fire(form, 'submit'); await settle(); await settle();
      out[path] = {open: itemDialog.open, actions: itemBox.querySelectorAll('form').map(f => f.getAttribute('action'))};
      ctx.HQSheet.close();
    }
    out.posts = paths;
  },



  async receiptScroll() {
    let stage, hold = false, held;
    fetchImpl = async (url, opts) => {
      if (opts?.method === 'POST') {
        stage = 'STRIP';
        return {ok: true, status: 200, headers: {get: () => 'application/json'}, json: async () => ({ok: true, kind: 'answered', id: 'a'.repeat(24)})};
      }
      if (url.startsWith(itemURL) && hold) await new Promise(r => { held = r });
      return {ok: true, status: 200, text: async () => url.startsWith(itemURL) ? 'ASK ' + stage : '<p>Queue</p>'};
    };
    const box = []; itemBox.top = 120; itemBox.scrollTo = o => box.push(o);
    const link = el('a', '', main, {'data-sheet': 'ask=0123456789abcdef'});
    link.closest = selector => selector === 'a[data-sheet]' ? link : null;
    const answer = async (top, touch) => {
      stage = 'OPEN'; receiptTop = top; hold = false;
      click(link); await settle(); await settle();
      itemBox.scrollTop = 466;
      const form = itemBox.querySelectorAll('form').find(f => f.getAttribute('action') === '/answer');
      hold = !!touch; fire(form, 'submit'); await settle(); await settle();
      if (touch) { for (const f of winListeners.touchstart || []) f({type: 'touchstart', touches: []}); hold = false; held() }
      await settle(); await settle();
      const r = {receipt: !!itemBox.querySelector('li.strip'), body: box.splice(0), page: out.scrolls.splice(0)};
      ctx.HQSheet.close(); await settle();
      return r;
    };
    out.above = await answer(40);
    out.visible = await answer(311);
    out.moved = await answer(40, true);
  },


  async flowOwnAnswer() {
    let stage = 'OPEN', mains = 0, applied = 0;
    ctx.HQApply = () => { applied++ };
    fetchImpl = async (url, opts) => {
      if (opts?.method === 'POST') { stage = 'STRIP';
        return {ok: true, status: 200, headers: {get: () => 'application/json'}, json: async () => ({ok: true, kind: 'answered', id: 'a'.repeat(24)})} }
      if (!url.startsWith(itemURL)) mains++;
      return {ok: true, status: 200, text: async () => url.startsWith(itemURL) ? 'ASK ' + stage : '<p>Flow</p>'};
    };
    const link = el('a', '', main, {'data-sheet': 'ask=0123456789abcdef'});
    link.closest = selector => selector === 'a[data-sheet]' ? link : null;
    click(link); await settle(); await settle();
    const form = itemBox.querySelectorAll('form').find(f => f.getAttribute('action') === '/answer');
    fire(form, 'submit'); await settle(); await settle(); await settle();
    out.flow = {receipt: !!itemBox.querySelector('li.strip'), applied, queueRefresh: mains};
  },

  async receiptPage() {
    let stage = 'REVIEW';
    fetchImpl = async (url, opts) => {
      if (opts?.method === 'POST') { stage = 'STRIP'; return {ok: true, status: 200, headers: {get: () => 'application/json'}, json: async () => ({ok: true, item: 'D1'})} }
      return {ok: true, status: 200, text: async () => 'ASK ' + stage};
    };
    const answer = async top => {
      receiptTop = top;
      fire(itemPage.querySelector('form'), 'submit'); await settle(); await settle(); await settle();
      return {receipt: !!itemPage.querySelector('li.strip'), page: out.scrolls.splice(0)};
    };
    out.above = await answer(48);
    stage = 'REVIEW'; ctx.HQSheet.page(); await settle(); await settle();
    out.visible = await answer(300);
  },
  async standaloneReviewTap() {
    const calls = [];
    const old = itemPage.querySelector('form');
    old.querySelector('#r-1').value = 'confirmed';
    fetchImpl = async (url, opts) => {
      calls.push([opts?.method || 'GET', url]);
      if (opts?.method === 'POST') {
        out.sentItem = opts.body.get('item');
        return {ok: true, status: 200, headers: {get: () => 'application/json'}, json: async () => ({ok: true, item: 'D1'})};
      }
      return {ok: true, status: 200, text: async () => 'ASK NEXT'};
    };
    fire(old, 'submit'); await settle(); await settle();
    const next = itemPage.querySelector('form');
    out.nextItem = Object.fromEntries(next.fields).item;
    out.cleared = old.querySelector('#r-1').value === '';
    out.calls = calls;
  },
  async queueCrossTab() {
    const get = text => ({ ok: true, status: 200, text: async () => text });
    const open = async () => { ctx.HQSheet.open('ask=0123456789abcdef'); await settle(); };
    const draft = () => {
      const a = itemBox.children[0], f = a.querySelector('form');
      f.querySelector('#r-1').value = 'unsent';
      const file = f.querySelector('#f-1'); file.files = [{name: 'picture.png'}]; return { f, file };
    };
    const receipt = 'ASK <p class="snote" data-ask-closed>';
    let closed = false, held, mains = 0;
    fetchImpl = (url, opts) => {
      if (opts?.method === 'POST') return Promise.resolve({ status: 409, headers: {get: () => 'application/json'},
        json: async () => ({ok: false, stale_ask: true, error: 'Already answered or acknowledged; this page is out of date.'}) });
      if (url.startsWith('/item/')) {
        if (held === true) return new Promise(r => { held = () => r(get(receipt)) });
        return Promise.resolve(get(closed ? receipt : 'ASK OPEN'));
      }
      mains++; return Promise.resolve(get('<p>Queue updated</p>'));
    };
    await open();
    let d = draft(); closed = true;
    onStream.changed({data: 'v2'}); await settle(); await settle();
    const first = itemBox.children[0];
    out.sse = { receipt: !!first.querySelector('[data-ask-closed]'), form: first.querySelectorAll('form').some(f => f.getAttribute('action') !== '/undo'),
      draft: first.querySelector('#r-1')?.value, picked: first.querySelector('#f-1') === d.file };
    const before = mains;
    ctx.HQSheet.close(); await settle(); await settle();
    out.appliedOnClose = mains > before && main.children.some(c => c.innerHTML === '<p>Queue updated</p>');
    out.iconOnClose = !!noteButton();
    closed = false; await open(); d = draft(); held = true;
    fire(d.f, 'submit'); await settle(); await settle();
    out.disabledUntilRefill = itemBox.children[0].querySelectorAll('form').every(f =>
      f._stale && f.querySelector('button').disabled) && typeof held === 'function';
    if (typeof held === 'function') held();
    await settle();
    const result = itemBox.children[0];
    out.stale = {receipt: !!result.querySelector('[data-ask-closed]'), form: result.querySelectorAll('form').some(f => f.getAttribute('action') !== '/undo'),
      draft: result.querySelector('#r-1')?.value, picked: result.querySelector('#f-1') === d.file};
  },

  async refreshOutOfOrder() {
    await outOfOrder(() => ctx.refresh('/', true), '<p>older</p>', '<p>newer</p>');
    out.main = main.children.map(c => c.innerHTML).join('');
  },

  async refreshTimeoutAfterNewer() {
    const held = []; fetchImpl = () => new Promise(r => held.push(r));
    ctx.refresh('/', true); ctx.refresh('/', true);
    held[1]({ ok: true, status: 200, text: () => Promise.resolve('<p>newer</p>') }); await settle(); await settle();
    for (const t of timers.slice()) if (t.f && t.ms === 10000) { const f = t.f; t.f = null; f() }
    await settle(); await settle();
    out.main = main.children.map(c => c.innerHTML).join('');
  },

  async noteOutsideMainBusy() {
    const d = new Element('dialog'); body.appendChild(d);
    const f = new Element('input'); f.type = 'file'; f.files = ['memo.m4a']; d.appendChild(f);
    document.activeElement = new Element('button');
    out.picked = ctx.busy();
    f.files = []; out.empty = ctx.busy();
  },


  async replyDraftSurvivesReload() {
    let q = question();
    document.activeElement = q.t; q.t.value = 'my reply draft'; fire(q.t, 'input');
    ctx.build('b2');
    click(noteButton()); await settle();
    out.tapped = { reloads: out.reloads, confirms: out.confirms || [] };
    main.children = []; idle(); q = question();   // the page as the new code serves it
    ctx.setup();
    out.restored = { value: q.t.value, open: [q.g.open, q.ask.open, q.more.open], busy: ctx.busy() };
    ctx.cleared(q.form);
    out.afterSend = ctx.localStorage.getItem('hq-replies');
    q.t.value = 'again'; fire(q.t, 'input'); main.children = []; ctx.setup();
    out.afterGone = ctx.localStorage.getItem('hq-replies');
  },

  async pictureBlocksReload() {
    const q = question();
    const f = el('input', '', q.form); f.type = 'file'; f.name = 'images'; f.files = [{ size: 1 }];
    ctx.build('b2');
    click(noteButton()); await settle();
    out.blocked = { reloads: out.reloads, spinning: noteButton().classList.contains('busy'), files: f.files.length };
    f.files = []; click(noteButton()); await settle();
  },

  async onlineClearsNoConnection() {
    typing(); ctx.build('b2'); ctx.navigator.onLine = false;
    click(noteButton()); await settle();
    out.offline = noteButton().querySelector('.ntxt').textContent;
    online();
    out.build = { label: noteButton().querySelector('.ntxt').textContent, off: noteButton().classList.contains('off'),
                  text: noteButton().getAttribute('aria-label'), reloads: out.reloads };
  },
  async onlineClearsRefreshOffline() {
    ctx.navigator.onLine = false;
    fetchImpl = () => Promise.reject(new TypeError('Load failed'));
    ctx.notice(true); click(noteButton()); await settle(); await settle();
    out.offline = noteButton().querySelector('.ntxt').textContent;
    online();
    out.label = noteButton().querySelector('.ntxt').textContent;
    out.off = noteButton().classList.contains('off');
  },

  async autoReloadOffline() {
    ctx.navigator.onLine = false; fetchImpl = ok;
    ctx.build('b2'); await settle();
    out.offline = { reloads: out.reloads, fetches: out.fetches, label: noteButton() && noteButton().querySelector('.ntxt').textContent };
    online(); await settle(); await settle();
  },

  async autoReloadRetries() {
    let n = 0;
    fetchImpl = () => (++n <= 2 ? Promise.reject(new TypeError('Load failed')) : ok());
    ctx.build('b2'); await settle(); await settle();
    out.delays = []; out.reloadsWhileDown = out.reloads;
    for (let i = 0; i < 2; i++) {
      const t = timers.filter(x => x.f).pop(); out.delays.push(t.ms);
      const f = t.f; t.f = null; f(); await settle(); await settle();
    }
  },

  async liveRegion() {
    typing(); ctx.build('b2'); await runTimers(1000);
    const r = document.getElementById('live-say');
    out.region = { text: r.textContent, role: r.getAttribute('role'), live: r.getAttribute('aria-live'), cls: r.className };
    r.textContent = 'read';   // a second announcement would empty and refill it
    ctx.notice(true, 'New question: X \u00b7 tap to show'); await runTimers(1000);
    out.after = r.textContent;
  },

  async stripTiming() {
    const { ul, prev, li, st } = answered(10000);
    out.inPlace = ul.children[0] === prev && ul.children[1] === st && !main.contains(li);
    out.toasts = !!document.getElementById('toasts');
    out.at0 = phase(st);
    const f = st.querySelector('.sfill');
    out.fill = { duration: f.style.animationDuration, delay: parseInt(f.style.animationDelay, 10) };
    await runTimers(9999);
    out.at9999 = phase(st);
    await runTimers(10000);
    out.at10000 = phase(st);

    click(st.querySelector('.stoggle'));
    out.opened = !st.querySelector('.smore').hidden;
    click(st.querySelector('.stoggle'));
    out.closed = st.querySelector('.smore').hidden;
  },

  async stripUntilRefresh() {
    const { st } = answered(0);
    await runTimers(0);
    fetchImpl = () => Promise.resolve({ ok: true, text: () => Promise.resolve('<p>new</p>') });
    ctx.refresh('/', false, true);
    await settle(); await settle();
    out.afterSwap = main.contains(st) && phase(st);
    ctx.notice(true, 'New question: X \u00b7 tap to show');
    const b = noteButton();
    for (const f of b.listeners.touchstart || []) f({});
    out.pressed = b.classList.contains('press');
    click(b);
    out.busyAtOnce = b.classList.contains('busy') && b.disabled;
    out.label = b.getAttribute('aria-label');
    out.stripGone = !main.contains(st);
    await settle(); await settle();
  },


  async noteSent() {
    const form = el('form', 'capture', main, { action: '/note' }); form.reset = () => {};
    const text = el('textarea', '', form);
    const err = el('p', 'nerr', form); err.hidden = true;
    const status = el('p', 'sr nstatus', form);
    const btn = el('button', 'primary', form); btn.type = 'submit'; btn.form = form; btn.textContent = 'Save to HQ';
    const fire = (type, target) => { const ev = { type, target, defaultPrevented: false, preventDefault() { this.defaultPrevented = true } };
      for (const f of docListeners[type] || []) f(ev); return ev };
    const look = () => ({ text: btn.textContent, sent: btn.classList.contains('sent'), status: status.textContent, err: err.hidden ? null : err.textContent });
    const save = () => ctx.done(form, '/note', { ok: true, kind: 'saved', token: 't2', status: 'Saved to HQ inbox: Call <the> plumber (note)' });
    save(); out.saved = look(); out.toasts = !!document.getElementById('toasts');
    fire('focusin', btn); fire('pointerdown', btn); out.afterOwnFocus = look().sent;
    out.tapSentPrevented = click(btn).defaultPrevented; out.afterTapSent = look();
    for (const k of ['focusin', 'pointerdown', 'input', 'change']) { save(); fire(k, text); out[k] = look().text }
    save(); fire('focusin', el('textarea', '', main)); out.outsideForm = look().sent;
    ctx.done(form, '/note', { ok: false, error: 'The voice memo is over 300 MB. Split the recording, then use the Send to HQ Shortcut.', toast: '<div>' });
    out.failed = look(); out.errorToasts = !!document.getElementById('toasts');
    fire('focusin', text); out.errorAfterFocus = look().err;
    fire('input', text); out.errorAfterInput = look().err;
  },


  async pickRefused() {
    const form = el('form', 'capture', main, { action: '/note' }); form.reset = () => {};
    const nerr = el('p', 'nerr', form); nerr.hidden = true;
    const fire = (type, target) => { const ev = { type, target, preventDefault() {} };
      for (const f of target.listeners[type] || []) f(ev); for (const f of docListeners[type] || []) f(ev) };
    const dialog = (id, input) => { const d = el('dialog', 'pick', form); d.id = id; el('label', 'pickbtn', d);
      const i = el('input', '', d, input); Object.assign(i, input); const p = el('p', 'derr', d); p.hidden = true; return { d, i, p } };
    const look = (p) => ({ dialog: p.hidden ? null : p.textContent, aboveSave: nerr.hidden ? null : nerr.textContent });
    const img = dialog('d-images', { type: 'file', name: 'images' });
    const files = n => Array.from({ length: n }, (_, k) => ({ name: 'p' + k + '.png', size: 10 }));
    img.i.files = files(9); fire('change', img.i); out.tooMany = look(img.p);
    img.i.files = files(1); fire('change', img.i); out.thenFine = look(img.p);
    img.i.files = files(9); fire('change', img.i); fire('close', img.d); out.closed = look(img.p);
    const voice = dialog('d-voice', { type: 'file', name: 'audio', id: 'f-voice' });
    ctx.voiceSetup();
    voice.i.files = [{ name: 'meeting.m4a', size: 60 << 20 }]; voice.i.value = 'meeting.m4a'; fire('change', voice.i);
    out.voiceFits = voice.i.value === 'meeting.m4a' && voice.p.hidden;
    voice.i.files = [{ name: 'long.m4a', size: 301 << 20 }]; voice.i.value = 'long.m4a'; fire('change', voice.i);
    out.voiceTooBig = Object.assign(look(voice.p), { cleared: voice.i.value === '' });
    let prevented = false, requests = 0;
    fetchImpl = () => { requests++; throw Error('oversized recording reached fetch') };
    for (const f of docListeners.submit || []) f({ target: form, preventDefault() { prevented = true } });
    out.voiceSubmit = { prevented, requests, message: nerr.textContent };
  },

  async stripUndo() {
    const { ul, prev, li, st } = answered(10000);
    ctx.done(st.querySelector('form.sundo'), '/undo', { ok: true, kind: 'undone', id: 'a'.repeat(24), token: 't2' });
    out.back = ul.children[0] === prev && ul.children[1] === li && !ul.contains(st);
  },


  async stripScroll() {
    const { st, li } = answered(10000);
    st.top = -300; await runTimers(320);
    out.above = out.scrolls.splice(0);
    li.top = 30; ctx.done(st.querySelector('form.sundo'), '/undo', { ok: true, kind: 'undone', id: 'a'.repeat(24), token: 't2' });
    out.underBand = out.scrolls.splice(0);
    main.children.slice().forEach(c => c.remove());
    const b = answered(10000); b.st.top = 200; await runTimers(320);
    out.visible = out.scrolls.splice(0);
  },


  async stripSwapScroll() {
    fetchImpl = () => Promise.resolve({ ok: true, text: () => Promise.resolve('<p>new</p>') });
    const cases = { pushedUp: [200, -300], scrolledAbove: [-500, -500], scrolledBelow: [1200, 1200], pushedBelow: [200, 1100], stays: [200, 200] };
    for (const [name, [before, after]] of Object.entries(cases)) {
      main.children.slice().forEach(c => c.remove()); ctx.unstrip();
      const { st } = answered(0); await runTimers(320); click(st.querySelector('.stoggle'));
      st.top = before; out.scrolls.splice(0);
      Object.defineProperty(main, 'textContent', { configurable: true, set(h) {
        this.children.slice().forEach(c => c.remove()); st.top = after;
      } });
      ctx.refresh('/', false, true); await settle(); await settle();
      delete main.textContent;
      out[name] = { open: st.classList.contains('open'), there: main.contains(st), scrolls: out.scrolls.splice(0) };
    }
  },

  async stripScrollCancelled() {
    for (const type of ['touchstart', 'wheel', 'keydown']) {
      main.children.slice().forEach(c => c.remove()); ctx.unstrip();
      const { st } = answered(10000); st.top = -300;
      for (const f of winListeners[type] || []) f({ type });
      await runTimers(320);
      out[type] = out.scrolls.splice(0);
    }
  },



  async stripScrollStopped() {
    const evs = { touchstart: { type: 'touchstart', touches: [] }, wheel: { type: 'wheel', deltaY: 120, deltaMode: 0 },
      wheelLines: { type: 'wheel', deltaY: 3, deltaMode: 1 }, keydown: { type: 'keydown' },
      touchmove: { type: 'touchmove', touches: [{}] }, pointerdown: { type: 'pointerdown', pointerType: 'touch' } };
    for (const [name, ev] of Object.entries(evs)) {
      main.children.slice().forEach(c => c.remove()); ctx.unstrip(); await runTimers(5000); out.scrolls.splice(0);
      const { st } = answered(10000); st.top = -300; await runTimers(320);
      const ours = out.scrolls.splice(0);
      for (const f of winListeners[ev.type] || []) f(ev);
      const stop = out.scrolls.splice(0);
      for (const f of winListeners[ev.type] || []) f(ev);
      out[name] = { ours: ours.length, stop, again: out.scrolls.splice(0) };
    }
    for (const f of winListeners.touchstart || []) f({ type: 'touchstart' });
    out.none = out.scrolls.splice(0);
  },

  async stripSwapDuringSwipe() {
    fetchImpl = () => Promise.resolve({ ok: true, text: () => Promise.resolve('<p>new</p>') });
    for (const type of ['touchstart', 'wheel', 'keydown']) {
      main.children.slice().forEach(c => c.remove()); ctx.unstrip(); await runTimers(5000);
      const { st } = answered(0); await runTimers(320); click(st.querySelector('.stoggle'));
      st.top = 200; out.scrolls.splice(0);
      Object.defineProperty(main, 'textContent', { configurable: true, set(h) {
        this.children.slice().forEach(c => c.remove()); st.top = -300;
      } });
      ctx.refresh('/', false, true);
      for (const f of winListeners[type] || []) f({ type });
      await settle(); await settle();
      delete main.textContent;
      out[type] = { open: st.classList.contains('open'), scrolls: out.scrolls.splice(0) };
    }
  },



  async stripSwapWhileScrolling() {
    fetchImpl = () => Promise.resolve({ ok: true, text: () => Promise.resolve('<p>new</p>') });
    let clock = 1e6; Date.now = () => clock;
    const fire = (type, ev) => { for (const f of winListeners[type] || []) f(Object.assign({ type }, ev)) };
    const down = { touches: [{}] }, up = { touches: [] };
    const cases = {
      fingerDown: () => fire('touchstart', down),
      swipeDown: () => { fire('touchstart', down); fire('scroll'); clock += 16; fire('scroll') },
      fling: () => { fire('touchstart', down); fire('scroll'); fire('touchend', up); clock += 200; fire('scroll'); clock += 200; fire('scroll'); clock += 100 },
      wheel: () => { fire('wheel', { deltaY: 100, deltaMode: 0 }); clock += 100; fire('scroll'); clock += 150 },
      tap: () => { fire('touchstart', down); fire('touchend', up); clock += 50 },
      flingOver: () => { fire('touchstart', down); fire('scroll'); fire('touchend', up); clock += 16; fire('scroll'); clock += 300 },
      shortened: () => { clock += 1000; fire('scroll') },
    };
    for (const [name, act] of Object.entries(cases)) {
      fire('touchend', up); clock += 5000;
      main.children.slice().forEach(c => c.remove()); ctx.unstrip(); await runTimers(5000);
      const { st } = answered(0); await runTimers(320); click(st.querySelector('.stoggle'));
      st.top = 200; act(); out.scrolls.splice(0);
      Object.defineProperty(main, 'textContent', { configurable: true, set(h) {
        this.children.slice().forEach(c => c.remove()); st.top = -300;
      } });
      ctx.refresh('/', false, true); await settle(); await settle();
      delete main.textContent;
      out[name] = out.scrolls.splice(0).length;
    }
  },





  async stripSwapAfterDetachedLift() {
    fetchImpl = () => Promise.resolve({ ok: true, text: () => Promise.resolve('<p>new</p>') });
    let clock = 2e6; Date.now = () => clock;
    const fire = (type, ev) => { for (const f of winListeners[type] || []) f(Object.assign({ type }, ev)) };
    const swap = async st => {
      st.top = 200;
      Object.defineProperty(main, 'textContent', { configurable: true, set(h) {
        this.children.slice().forEach(c => c.remove()); st.top = -300;
      } });
      ctx.refresh('/', false, true); await settle(); await settle();
      delete main.textContent;
      return out.scrolls.splice(0).length;
    };
    const ready = async () => {
      main.children.slice().forEach(c => c.remove()); ctx.unstrip(); await runTimers(5000);
      const { st } = answered(0); await runTimers(320); click(st.querySelector('.stoggle')); out.scrolls.splice(0);
      return st;
    };
    let st = await ready();
    const row = el('li', 'row', main); const finger = { identifier: 7 };
    fire('touchstart', { target: row, touches: [finger], changedTouches: [finger] });
    out.fingerDown = await swap(st);
    out.detached = !main.contains(row) || !main.children.includes(row);
    for (const f of row.listeners.touchend || []) f({ type: 'touchend', target: row, touches: [], changedTouches: [finger] });
    clock += 1000;
    out.idleAfter = await swap(st);
    st = await ready(); clock += 5000;
    const row2 = el('li', 'row', main); const f2 = { identifier: 8 };
    fire('touchstart', { target: row2, touches: [f2], changedTouches: [f2] });
    for (const f of row2.listeners.touchmove || []) f({ type: 'touchmove', target: row2, touches: [f2], changedTouches: [f2] });
    clock += 1000; out.restingNow = await swap(st);
    clock += 1900; out.still29 = await swap(st);
    clock += 2000; out.still49 = await swap(st);
    clock += 5700; out.expired = await swap(st);
  },


  async stripLiftSignals() {
    fetchImpl = () => Promise.resolve({ ok: true, text: () => Promise.resolve('<p>new</p>') });
    let clock = 3e6; Date.now = () => clock;
    const fire = (type, ev) => { for (const f of winListeners[type] || []) f(Object.assign({ type }, ev)) };
    const signals = {
      pointerup: () => fire('pointerup', { pointerType: 'touch' }),
      pagehide: () => fire('pagehide', {}),
      hidden: () => { document.visibilityState = 'hidden'; for (const f of docListeners.visibilitychange || []) f({}); document.visibilityState = 'visible' },
      pointercancel: () => fire('pointercancel', { pointerType: 'touch' }),
      mouseup: () => fire('pointerup', { pointerType: 'mouse' }),
    };
    for (const [name, signal] of Object.entries(signals)) {
      fire('touchend', { touches: [] }); clock += 20000;
      main.children.slice().forEach(c => c.remove()); ctx.unstrip(); await runTimers(5000);
      const { st } = answered(0); await runTimers(320); click(st.querySelector('.stoggle')); out.scrolls.splice(0);
      const row = el('li', 'row', main); const finger = { identifier: 9 };
      fire('touchstart', { target: row, touches: [finger], changedTouches: [finger] });
      clock += 100; signal(); clock += 100;
      st.top = 200;
      Object.defineProperty(main, 'textContent', { configurable: true, set(h) {
        this.children.slice().forEach(c => c.remove()); st.top = -300;
      } });
      ctx.refresh('/', false, true); await settle(); await settle();
      delete main.textContent;
      out[name] = out.scrolls.splice(0).length;
    }
  },

  async stripWaitNo() {
    const { st } = answered(0);
    await runTimers(0);
    ctx.done(st.querySelector('form.swait'), '/retract', { ok: true, kind: 'retracted', id: 'a'.repeat(24) });
    out.sent = phase(st);
    const row = new Element('li'); row.id = 'aROW'; row.setAttribute('data-state', 'restored');
    fetchImpl = () => Promise.resolve({ ok: true, text: () => Promise.resolve('<p>new</p>') });
    ctx.refresh('/', false, true);
    await settle(); await settle();
    main.appendChild(row); ctx.keepStrips();
    out.restored = phase(st);
    const ask = new Element('li'); ask.id = 'aASK'; main.appendChild(ask); ctx.keepStrips();
    out.askBack = main.contains(st);
  },


  async pickerBusy() {
    const sel = new Element('select');
    sel.options = [{ defaultSelected: false }, { defaultSelected: false }, { defaultSelected: false }]; sel.selectedIndex = 0;
    document.querySelectorAll = s => (/select/.test(s) ? [sel] : []);
    out.untouched = ctx.busy();
    sel.selectedIndex = 2; out.picked = ctx.busy();
    sel.options[2].defaultSelected = true; out.draftDesk = ctx.busy();
    sel.selectedIndex = 0; out.backToHq = ctx.busy();
  },

  async hashOpensAsk() {
    const group = main.appendChild(new Element('details'));
    const li = group.appendChild(new Element('li')); li.id = 'a0123456789';
    ctx.location.hash = '#nothing'; for (const f of winListeners.hashchange || []) f({});
    out.openedByOther = !!group.open;
    ctx.location.hash = '#a0123456789'; for (const f of winListeners.hashchange || []) f({});
    out.groupOpen = !!group.open; out.scrolled = !!li.scrolled;
  },

  async thumbnail() {
    const thumbs = main.appendChild(new Element('span')); thumbs.className = 'thumbs';
    const a = thumbs.appendChild(new Element('a')); a.setAttribute('href', '/attachments/abc-1.png');
    const img = a.appendChild(new Element('img'));
    const ev = click(img);
    const viewer = walk(body, e => e !== body && e.tagName === 'DIV' && e.children.some(c => c.tagName === 'IMG'));
    out.prevented = ev.defaultPrevented;
    out.viewerSrc = viewer ? viewer.children.find(c => c.tagName === 'IMG').src : null;
    out.viewerInMain = viewer ? main.contains(viewer) : null;
    if (viewer) { click(viewer); out.closedByTap = !body.contains(viewer) }
    if (viewer) {
      const again = (click(img), walk(body, e => e !== body && e.tagName === 'DIV' && e.children.some(c => c.tagName === 'IMG')));
      for (const f of docListeners.keydown || []) f({ key: 'Escape' });
      out.closedByEscape = !!again && !body.contains(again);
      const third = (click(img), walk(body, e => e !== body && e.tagName === 'DIV' && e.children.some(c => c.tagName === 'IMG')));
      const t = (y) => ({ touches: [{ clientX: 0, clientY: y }], changedTouches: [{ clientX: 0, clientY: y }] });
      (third.listeners.touchstart || []).forEach(f => f(t(100)));
      (third.listeners.touchend || []).forEach(f => f(t(260)));
      out.closedBySwipe = !body.contains(third);
    }
  },


  async copy() {
    const btn = el('button', 'copy', main, { 'data-copy': 'Pick one?\n\nA: yes\nB: no' });
    const icon = el('svg', '', btn), label = el('span', 'ctxt', btn);
    ctx.navigator.clipboard = { writeText: t => { out.written = t; return Promise.resolve() } };
    out.prevented = click(icon).defaultPrevented; await settle();
    out.copied = { label: label.textContent, done: btn.classList.contains('done') };
    await runTimers(1499);
    out.held = label.textContent;
    await runTimers(1500);
    out.after = { label: label.textContent, done: btn.classList.contains('done') };
    Element.prototype.select = function () { out.selected = this.value };
    Element.prototype.setSelectionRange = function () {};
    document.execCommand = c => { out.exec = c; return true };
    ctx.navigator.clipboard = { writeText: () => Promise.reject(new Error('NotAllowedError')) };
    click(icon); await settle(); await settle();
    out.fallback = { label: label.textContent, left: !!walk(body, e => e.tagName === 'TEXTAREA') };
    delete ctx.navigator.clipboard; out.selected = null;
    document.execCommand = () => false;
    click(icon); await settle();
    out.failed = label.textContent;
  },

  async doc() {
    const ul = el('ul', 'docs', main), chip = el('a', 'doc', el('li', '', ul), { href: '/doc/abc-1.md' });
    out.prevented = click(el('span', '', chip)).defaultPrevented; await settle();
  },

  async gallery() {
    const thumbs = main.appendChild(new Element('span')); thumbs.className = 'thumbs';
    const links = ['/attachments/g-1.png', '/attachments/g-2.png', '/attachments/g-3.png'].map(h => {
      const a = thumbs.appendChild(new Element('a')); a.setAttribute('href', h); a.appendChild(new Element('img')); return a });
    click(links[1].children[0]);
    const v = document.getElementById('viewer');
    const src = () => v.children.find(c => c.tagName === 'IMG').src;
    const count = () => (v.children.find(c => c.tagName === 'SPAN') || {}).textContent;
    const t = (x) => ({ touches: [{ clientX: x, clientY: 0 }], changedTouches: [{ clientX: x, clientY: 0 }] });
    const swipe = (a, b) => { v.listeners.touchstart.forEach(f => f(t(a))); v.listeners.touchend.forEach(f => f(t(b))) };
    const key = k => (docListeners.keydown || []).forEach(f => f({ key: k }));
    out.steps = [[src(), count()]];
    swipe(300, 100); out.steps.push([src(), count()]);      // swipe left: next
    swipe(300, 100); out.steps.push([src(), count()]);      // wraps to the first
    key('ArrowLeft'); out.steps.push([src(), count()]);
    out.openAfterMoves = body.contains(v);
    ctx.openImages(['/x/one.jpg'], 5); const one = document.getElementById('viewer');
    out.single = [one.children.find(c => c.tagName === 'IMG').src, one.children.filter(c => c.tagName !== 'BUTTON').length,
                  one.children.filter(c => c.tagName === 'BUTTON').map(c => c.getAttribute('aria-label'))];
  },

  async buttons() {
    ctx.openImages(['/a/1.png', '/a/2.png', '/a/3.png'], 0);
    const v = document.getElementById('viewer');
    const src = () => v.children.find(c => c.tagName === 'IMG').src;
    const button = l => v.children.find(c => c.tagName === 'BUTTON' && c.getAttribute('aria-label') === l);
    out.labels = v.children.filter(c => c.tagName === 'BUTTON').map(c => c.getAttribute('aria-label'));
    out.steps = [src()];
    click(button('Next image')); out.steps.push(src());
    click(button('Previous image')); click(button('Previous image')); out.steps.push(src());
    out.openAfterArrows = body.contains(v);
    click(button('Close')); out.closedByX = !body.contains(v);
  },

  async refreshFails() {
    fetchImpl = () => Promise.reject(new TypeError('Load failed'));
    ctx.notice(true);
    click(noteButton()); await settle(); await settle();
  },

  async refreshHangs() {
    fetchImpl = (u, o) => new Promise((_, rej) => { if (o && o.signal) o.signal.addEventListener('abort', () => rej(new Error('aborted'))) });
    ctx.notice(true);
    click(noteButton()); await settle();
    out.reloadsBeforeTimeout = out.reloads;
    await runTimers(60000);
  },

  async refreshWorks() {
    fetchImpl = () => Promise.resolve({ ok: true, text: () => Promise.resolve('<p>new</p>') });
    ctx.notice(true);
    click(noteButton()); await settle(); await settle();
    out.mainHtml = main.children.map(c => c.innerHTML).join('');
  },

  async newBuildWhileTyping() {
    served.build = 'b2';
    document.activeElement = new Element('textarea');
    fetchImpl = () => Promise.resolve({ ok: true, text: () => Promise.resolve('<p>new</p>') });
    ctx.notice(true);
    click(noteButton()); await settle(); await settle();
  },

  async noMainWhileTyping() {
    served.main = false;
    document.activeElement = new Element('textarea');
    fetchImpl = () => Promise.resolve({ ok: true, text: () => Promise.resolve('<p>login</p>') });
    ctx.notice(true);
    click(noteButton()); await settle(); await settle();
  },

  async refreshOffline() {
    ctx.navigator.onLine = false;
    fetchImpl = () => Promise.reject(new TypeError('Load failed'));
    ctx.notice(true);
    click(noteButton()); await settle(); await settle();
  },

  async newBuildIdle() {
    fetchImpl = () => Promise.resolve({ ok: true, text: () => Promise.resolve('<p>new</p>') });
    ctx.build('b2'); await settle(); await settle();
    out.fetches0 = out.fetches;
  },


  async newBuildWhileBusy() {
    typing();
    ctx.build('b2');
    out.whileBusy = { reloads: out.reloads, label: noteButton() && noteButton().querySelector('.ntxt').textContent,
                      text: noteButton() && noteButton().getAttribute('aria-label'), build: noteButton() && noteButton().classList.contains('build') };
    ctx.notice(true, 'New question: X \u00b7 tap to show');
    out.afterData = { label: noteButton().querySelector('.ntxt').textContent, text: noteButton().getAttribute('aria-label') };
    tick(); out.stillTyping = out.reloads;
    fetchImpl = () => Promise.resolve({ ok: true, text: () => Promise.resolve('<p>new</p>') });
    idle(); tick(); await settle(); await settle();
  },

  async newBuildTap() {
    typing(); ctx.build('b2'); idle();
    click(noteButton()); await settle(); await settle();
  },

  async newBuildTapOffline() {
    typing();
    ctx.build('b2');
    ctx.navigator.onLine = false;
    click(noteButton()); await settle();
    out.label = noteButton().querySelector('.ntxt').textContent;
  },

  async dataWhileBusy() {
    typing();
    ctx.notice(true, 'New question: X \u00b7 tap to show');
    out.label = noteButton().querySelector('.ntxt').textContent;
    out.build = noteButton().classList.contains('build');
  },

  async whatChanged() {
    const row = (kind, sig, o) => Object.assign({ kind, sig, say: 'T', urgent: false, space: 'Tooling', group: 'g2', seen: true, reading: false }, o);
    const open = n => n.group === 'g1';
    const run = (a, b) => ctx.label(ctx.whatChanged(a, b, open));
    out.cases = {
      nothing: run({ a: row('ask', '1') }, { a: row('ask', '1') }),
      hiddenChange: run({ a: row('answer', '1', { seen: false }) }, { a: row('answer', '2', { say: 'Your answer, delivered: Pick' }) }),
      seenChange: run({ a: row('answer', '1') }, { a: row('answer', '2', { say: 'Your answer, delivered: Pick' }) }),
      noteSent: run({ n: row('note', '1') }, { n: row('note', '2', { say: 'Your note, sent to Tooling: Fix it' }) }),
      newClosedGroup: run({}, { b: row('ask', '1', { say: 'Rename it?' }) }),
      newOpenGroup: run({}, { b: row('ask', '1', { group: 'g1', say: 'Rename it?' }) }),
      newUrgent: run({}, { b: row('ask', '1', { urgent: true, say: 'Site down' }) }),
      newNote: run({}, { n: row('note', '1', { group: 'g1' }) }),
      newReply: run({}, { r: row('reply', '1', { group: '', say: 'Done in #42.' }) }),
      goneReading: run({ a: row('ask', '1', { reading: true, say: 'Pick one' }) }, {}),
      goneNotReading: run({ a: row('ask', '1') }, {}),
      two: run({ a: row('answer', '1'), n: row('note', '1') }, { a: row('answer', '2', { say: 'A' }), n: row('note', '2', { say: 'N' }) }),
    };
  },
};

(async () => {
  await scenarios[scenario]();
  const b = noteButton();
  out.button = b ? { text: b.getAttribute('aria-label') || b.textContent, disabled: !!b.disabled, cls: b.className } : null;
  process.stdout.write(JSON.stringify(out));
})().catch(e => { process.stdout.write(JSON.stringify({ error: String(e && e.stack || e) })); process.exit(1) });
