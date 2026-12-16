


































'use strict';
const fs = require('fs');
const vm = require('vm');

const [, , file, scenario, motion] = process.argv;
const SHEETS = ['sheet', 'deeplink', 'sheetlive', 'gone', 'filter', 'lazy', 'same', 'order', 'pagedraft', 'itemlive', 'itemliveAlias', 'build', 'calm'];
let clock = 1_796_500_000_000;
const appends = [];  // every arrow as it joined the page: its opacity then, and its label
let writes = 0;      // path geometry written (a `d` attribute set)

function parts(sel) {
  return sel.trim().split(/\s+/).map(part => {
    const m = part.match(/^([a-z]*)(?:#([\w-]+))?((?:\.[\w-]+)*)((?:\[[^\]]+\])*)$/i);
    return m && { tag: m[1].toUpperCase(), id: m[2] || null, cls: m[3].split('.').filter(Boolean),
                  attrs: [...m[4].matchAll(/\[([\w-]+)(?:="?([^"\]]*)"?)?\]/g)].map(x => [x[1], x[2]]) };
  });
}

class Element {
  constructor(tag, rect) {
    this.tagName = tag.toUpperCase(); this.children = []; this.parentNode = null; this.attrs = {};
    this.style = {}; this.dataset = {}; this._text = ''; this.id = ''; this.open = false; this.rect = rect;
    this.hidden = false; this.scrollTop = 0; this.listeners = {};
    this._cls = new Set();
    this.classList = { add: (...c) => c.forEach(x => this._cls.add(x)), remove: (...c) => c.forEach(x => this._cls.delete(x)),
                       contains: c => this._cls.has(c) };
  }
  get parentElement() { return this.parentNode }
  get firstElementChild() { return this.children[0] || null }
  get textContent() { return this._text + this.children.map(c => c.textContent).join('') }
  set textContent(v) { this._text = String(v); this.children.forEach(c => { c.parentNode = null }); this.children = [] }
  get href() { return this.attrs.href }
  setAttribute(k, v) {
    this.attrs[k] = String(v);
    if (k === 'class') this._cls = new Set(String(v).split(/\s+/));
    if (k === 'd' && this.tagName === 'PATH') writes++;
  }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null }
  hasAttribute(k) { return k in this.attrs }
  removeAttribute(k) { delete this.attrs[k] }
  appendChild(c) {
    if (c.parentNode) c.remove(); c.parentNode = this; this.children.push(c);
    if (this.id === 'flow-arrows') appends.push({ opacity: c.style.opacity === undefined ? null : Number(c.style.opacity),
                                                  transition: c.style.transition || null, fresh: c.classList.contains('fresh') });
    return c;
  }
  remove() { const p = this.parentNode; if (p) { p.children = p.children.filter(x => x !== this); this.parentNode = null } }
  replaceWith(...ns) {
    if (this === page.main) { page.main = ns[0]; return }
    const p = this.parentNode; if (!p) return;
    const i = p.children.indexOf(this); ns.forEach(n => { n.parentNode = p });
    p.children.splice(i, 1, ...ns); this.parentNode = null;
  }
  replaceChild(c, old) { if (c.parentNode) c.remove(); const i = this.children.indexOf(old); c.parentNode = this;
    this.children.splice(i, 1, c); old.parentNode = null; return old }
  contains(x) { for (; x; x = x.parentNode) if (x === this) return true; return false }
  one(p) {
    return (!p.tag || this.tagName === p.tag) && (!p.id || this.id === p.id) && p.cls.every(c => this._cls.has(c)) &&
      p.attrs.every(([k, v]) => { const got = k === 'id' ? (this.id || null) : this.getAttribute(k); return v === undefined ? got !== null : got === v });
  }
  matches(sel) {
    const ps = parts(sel);
    if (ps.some(p => !p) || !this.one(ps[ps.length - 1])) return false;
    let e = this.parentNode;
    for (let i = ps.length - 2; i >= 0; i--) { while (e && !e.one(ps[i])) e = e.parentNode; if (!e) return false; e = e.parentNode }
    return true;
  }
  closest(sel) { for (let e = this; e; e = e.parentNode) if (e.matches(sel)) return e; return null }
  all() { return this.children.flatMap(c => [c, ...c.all()]) }
  querySelectorAll(sel) { const ss = sel.split(','); return this.all().filter(e => sel === 'path' ? e.tagName === 'PATH' : ss.some(s => e.matches(s))) }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null }
  getBoundingClientRect() { const r = this.rect || [0, 0, 0, 0]; return { left: r[0], top: r[1], right: r[0] + r[2], bottom: r[1] + r[3], width: r[2], height: r[3] } }
  getTotalLength() { return 100 }
  getPointAtLength(l) {  // along the straight line from the path's first point to its last
    const n = (this.getAttribute('d') || '').match(/-?\d+(?:\.\d+)?/g) || ['10', '10'], t = l / 100;
    const [x0, y0, x1, y1] = [n[0], n[1], n[n.length - 2], n[n.length - 1]].map(Number);
    return { x: x0 + (x1 - x0) * t, y: y0 + (y1 - y0) * t };
  }
  addEventListener(t, f) { (this.listeners[t] = this.listeners[t] || []).push(f) }
  focus() { document.activeElement = this }
  showModal() { this.open = true; document.activeElement = this.querySelector('.fs-close') }
  close() { this.open = false }
}

function mk(tag, parent, opts = {}) {
  const e = new Element(tag, opts.rect);
  if (opts.id) e.id = opts.id;
  (opts.cls || []).forEach(c => e._cls.add(c));
  Object.entries(opts.attrs || {}).forEach(([k, v]) => e.setAttribute(k, v));
  if (opts.open) e.open = true;
  if (opts.text) e._text = opts.text;
  if (parent) parent.appendChild(e);
  return e;
}


const view = scenario === 'view';
const root = mk('div', null, { id: 'flow', cls: view ? ['deskview'] : [], rect: [0, 0, 393, 900] });
root.clientWidth = 393;
const svg = mk('svg', root, { id: 'flow-arrows' });
const you = mk('section', root, { id: 'you', cls: ['you', 'card'], rect: [20, 20, 353, 70] });
const desk = view ? null : mk('details', root, { id: 'd-tools', cls: ['desk'], rect: [10, 100, 370, 350],
                                                 open: !['collapsed', 'unfold'].includes(scenario) });
const head = view ? mk('section', root, { id: 'd-tools', cls: ['dhead', 'card'], rect: [0, 100, 393, 50] })
                  : mk('summary', desk, { rect: [10, 100, 370, 50] });
const body = view ? mk('section', root, { cls: ['dsec'] }) : mk('div', desk, { cls: ['dbody'], rect: [10, 150, 370, 300] });
const lead = mk('a', mk('li', body, { cls: ['sess'] }), { id: 's-lead', cls: ['card'], rect: view ? [0, 160, 393, 44] : [20, 160, 350, 44] });
let holder = body, stand = null;  // where the worker sits, and the box that stands in for it while that is folded
if (scenario === 'others') {
  holder = mk('details', body, { id: 'o-tools', cls: ['others'] });
  stand = mk('summary', holder, { rect: [20, 270, 350, 44] });
} else if (scenario === 'project') {
  holder = mk('details', body, { id: 'd-proj', cls: ['desk', 'proj'] });
  stand = mk('summary', holder, { rect: [30, 330, 340, 48] });
}
const worker = mk('a', mk('li', holder, { cls: ['sess'] }), { id: 's-worker', cls: ['card'], rect: view ? [26, 220, 367, 44] : [40, 220, 330, 44] });
const far = scenario === 'past' ? mk('a', mk('li', body, { cls: ['sess'] }), { id: 's-far', cls: ['card'], rect: [40, 280, 330, 44] }) : null;
const data = mk('script', root, { id: 'flow-data' });
const TEXT = { crowded: [200, 110, 150, 30], nowhere: [0, 0, 393, 900] }[scenario];
if (TEXT) mk('p', root, { rect: TEXT, text: 'Item 17 of Forge / forge: a long line' });
const pickup = { id: 'pickup:1', kind: 'pickup', label: 'picked up', at: clock - 2_000, src: 'd-tools', dst: 's-worker', say: 'x' };
const ev = {
  refresh: { id: 'ask:1', kind: 'ask', label: 'ask', at: clock - 60_000, src: 's-lead', dst: 'you', say: 'x' },
  ask: { id: 'ask:1', kind: 'ask', label: 'ask', at: clock - 2_000, src: 's-lead', dst: 'you', say: 'x' },
  crowded: { id: 'ask:1', kind: 'ask', label: 'ask', at: clock - 2_000, src: 's-lead', dst: 'you', say: 'x' },
  nowhere: { id: 'ask:1', kind: 'ask', label: 'ask', at: clock - 2_000, src: 's-lead', dst: 'you', say: 'x' },
  pickup, view: pickup,
  done: { id: 'done:1', kind: 'done', label: 'done', at: clock - 2_000, src: 's-worker', dst: 'd-tools', say: 'x' },
  past: { id: 'message:1', kind: 'message', label: 'message', at: clock - 2_000, src: 's-lead', dst: 's-far', say: 'x' },
}[scenario] || { id: 'message:1', kind: 'message', label: 'message', at: clock - 2_000, src: 's-lead', dst: 's-worker', say: 'x' };
data._text = JSON.stringify({ now: clock, arrow_ms: 150_000, events: SHEETS.includes(scenario) ? [] : [ev] });

const ITEM = 'item=hub-node:/d^gate', AGENT = 'agent=hub-node/t2';
function mainPage() {
  const m = mk('main', null);
  mk('a', m, { cls: ['row'], attrs: { 'data-sheet': ITEM, href: '/flow?item=x' } });
  const hist = mk('section', m, { cls: ['hist'] });
  ['', 'needs', 'bots'].forEach(f => mk('a', hist, { cls: ['hf'], attrs: Object.assign({ 'data-f': f }, f ? {} : { 'aria-current': 'true' }) }));
  mk('a', mk('p', mk('div', hist, { cls: ['hbody'], attrs: { 'data-hist': '/flow?hist=1' } }), { cls: ['hload'] }), { attrs: { href: '/flow?h=all#history' } });
  const q = mk('details', m, { id: 'q-you-fyi', cls: ['q'], attrs: { 'data-rows': '/flow?rows=fyi' } });
  q.dataset.rows = '/flow?rows=fyi';
  mk('summary', q); mk('p', q, { cls: ['qload'] });
  if (scenario.startsWith('itemlive')) {
    const box = mk('div', m, {cls: ['sheetpage'], attrs: {'data-ask-item': '0123456789abcdef'}});
    box.dataset.askItem = '0123456789abcdef';
    const a = mk('article', box, {cls: ['sheet']});
    const f = mk('form', a, {attrs: {action: '/answer'}});
    mk('textarea', f, {id: 'r-1'}).value = '';
    Object.assign(mk('input', f, {id: 'f-1', attrs: {type: 'file'}}), {type: 'file', files: []});
  }
  if (scenario === 'pagedraft' || scenario === 'calm') {   // an item's own page: its reply box and picture input
    mk('textarea', m, { id: 'r-1' }).value = ''; Object.assign(mk('input', m, { id: 'f-1', attrs: { type: 'file' } }), { type: 'file', files: [] });
  }
  return m;
}
const page = { main: SHEETS.includes(scenario) ? mainPage() : mk('main', null) };
const dialog = mk('dialog', null, { id: 'fsheet' });
const back = mk('button', dialog, { cls: ['fs-back'] }); back.hidden = true;
const closeBtn = mk('button', dialog, { cls: ['fs-close'] });
const sheetBody = mk('div', dialog, { cls: ['fs-body'] });

const trees = () => [root, page.main, ...(SHEETS.includes(scenario) ? [dialog] : [])];
const everything = () => trees().flatMap(t => [t, ...t.all()]);
const listeners = { document: {}, window: {} };
const fetched = [], conditional = [], pages = [];  // every URL fetched; and the If-None-Match each was asked with
const document = {
  body: { dataset: Object.assign({ events: '/events?k=1', version: 'v1' }, scenario === 'same' ? { tag: 'W/"p1"' } : {}) },
  hidden: false, activeElement: null, referrer: '', documentElement: new Element('html'),
  dispatchEvent: () => true,
  getElementById: id => everything().find(e => e.id === id) || null,
  querySelector: sel => everything().find(e => e.matches(sel)) || null,
  querySelectorAll: sel => everything().filter(e => e.matches(sel)),
  contains: x => everything().includes(x),
  addEventListener: (t, f) => { (listeners.document[t] = listeners.document[t] || []).push(f) },
  createElementNS: (_, name) => new Element(name),
  createElement: name => new Element(name),

  createTreeWalker: r => { const ns = r.all().filter(e => e._text).map(e => ({ nodeValue: e._text, parentElement: e }));
                           return { nextNode: () => ns.shift() || null } },
  createRange: () => ({ selectNodeContents(n) { this.n = n },
                        getClientRects() { const b = this.n.parentElement.getBoundingClientRect(); return b.width ? [b] : [] } }),
};
const frames = [];
const observers = [];
const sources = [];
class EventSource {
  constructor() { this.l = {}; sources.push(this) }
  addEventListener(t, f) { this.l[t] = f }
  close() {}
}
class ResizeObserver {
  constructor(f) { this.f = f; this.seen = []; observers.push(this) }
  observe(x) { this.seen.push(x.id) }
  disconnect() { this.seen = [] }
}

const entries = [{ state: null, hash: scenario === 'deeplink' ? '#item=hub-node%3A%2Fd%5Egate' : '' }];
let at = 0;
let reloads = 0;
const path = scenario === 'itemlive' ? '/item/0123456789abcdef' : '/flow';
const location = {
  href: path, pathname: path, search: scenario === 'itemliveAlias' ? '?ask=0123456789abcdef' : '', get hash() { return entries[at].hash },
  reload: () => { reloads++; },
};
const history = {
  get state() { return entries[at].state }, get length() { return entries.length },
  pushState(state, _, url) { entries.length = at + 1; entries.push({ state, hash: url.startsWith('#') ? url : '' }); at++ },
  replaceState(state, _, url) { entries[at] = { state, hash: url.includes('#') ? url.slice(url.indexOf('#')) : '' } },
  go(n) { at = Math.max(0, Math.min(entries.length - 1, at + n)); setImmediate(() => fire(listeners.window, 'popstate', {})) },
  back() { this.go(-1) },
};
const stored = {};
const sheetText = url => (scenario === 'gone' ? null : 'SHEET ' + decodeURIComponent(url));
const ctx = {
  document, console, location, history, matchMedia: q => ({ matches: /reduce/.test(q) ? motion === 'reduce' : false }),
  addEventListener: (t, f) => { (listeners.window[t] = listeners.window[t] || []).push(f) },
  CustomEvent: class { constructor(type, o) { this.type = type; this.detail = (o || {}).detail } },
  scrollTo: () => {}, scrollY: 0, EventSource, ResizeObserver, CSS: { escape: s => s },
  sessionStorage: { getItem: k => (k in stored ? stored[k] : null), setItem: (k, v) => { stored[k] = String(v) } },
  requestAnimationFrame: f => frames.push(f), setInterval: () => 1, clearInterval: () => {}, setTimeout: () => 1, clearTimeout: () => {},
  fetch: (url, o) => {
    if (scenario === 'order' && !/[?&](frag|rows|hist)=/.test(url))   // the page's redraws: held until the scenario answers
      return new Promise(r => { fetched.push(url); pages.push(r) });
    fetched.push(url);
    const held = ((o || {}).headers || {})['If-None-Match'] || null;
    conditional.push(held);
    const answer = (status, text, tag) => Promise.resolve({ ok: status === 200, status, text: () => Promise.resolve(text),
                                                         headers: { get: k => (k === 'ETag' ? tag : null) } });
    if (scenario.startsWith('itemlive')) return answer(200, /frag=1/.test(url) ? 'ACK FRAGMENT' : 'ACK PAGE', null);
    if (/[?&]frag=1/.test(url)) {
      if (scenario === 'gone' && url.startsWith('/item/'))
        return answer(404, '<article class="sheet">Already answered or closed. This page is up to date.</article>', null);
      const text = sheetText(url);
      return answer(text === null ? 404 : 200, text, null);
    }
    const tag = 'W/"' + (/rows=|hist=/.test(url) ? url : 'p1') + '"';
    if (held === tag) return answer(304, '', tag);
    if (/[?&]rows=/.test(url)) return answer(200, 'ROWS ' + url, tag);
    if (/[?&]hist=1/.test(url)) return answer(200, 'HIST ' + url, tag);
    return answer(200, 'PAGE', tag);
  },
  DOMParser: class {
    parseFromString(text) {
      if (text.startsWith('ACK')) {
        const a = mk('article', null, {cls: ['sheet']});
        mk('p', a, {attrs: {'data-ask-closed': ''}, text: 'Acknowledged'});
        return {querySelector: sel => sel === 'article.sheet' ? a : null, body: {dataset: {}}};
      }
      if (text === 'PAGE') return { querySelector: () => (SHEETS.includes(scenario) ? mainPage() : mk('main', null)), body: { dataset: { version: 'v2' } } };
      if (/^(ROWS|HIST) /.test(text)) return { body: { childNodes: [mk('ul', null, { cls: [text.slice(0, 4).toLowerCase()], text })] } };

      const art = mk('article', null, { cls: ['sheet'], text });
      if (text.includes('item=')) mk('a', art, { cls: ['row'], attrs: { 'data-sheet': AGENT, href: '/flow?agent=x' } });
      return { querySelector: sel => (sel === 'article.sheet' ? art : null), body: { dataset: {} } };
    }
  },
  URL, Date: { now: () => clock },
  Math, JSON, Promise, Number, String, Object,
};
ctx.window = ctx;  // the page's globals are window's

let lit = 0;
ctx.HQUpdated = () => { lit++ };
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(file, 'utf8'), ctx);

function fire(where, type, event) { (where[type] || []).forEach(f => f(event)) }
function flush() { frames.splice(0).forEach(f => f()) }  // the frames asked for so far; one that asks for another waits
const turn = () => new Promise(r => setImmediate(r));
async function settle() { for (let i = 0; i < 6; i++) await turn() }

async function live(v) { sources[0].l.flow({ data: v }); await settle(); await settle(); ctx.HQApply() }
function click(target) {
  const e = { target, button: 0, defaultPrevented: false, preventDefault() { this.defaultPrevented = true } };
  fire(listeners.document, 'click', e);
  return e.defaultPrevented;
}
const arrows = () => svg.children.map(g => {
  const text = g.querySelector('text');
  return { opacity: Number(g.style.opacity), label: text.textContent, d: g.querySelector('path').getAttribute('d'),
           at: [Number(text.getAttribute('x')), Number(text.getAttribute('y')), text.getAttribute('text-anchor')],
           src: g.getAttribute('data-src'), dst: g.getAttribute('data-dst') };
});
const sheetState = () => ({ open: dialog.open, text: sheetBody.textContent, back: !back.hidden, hash: location.hash,
                            entries: entries.length, at, focus: document.activeElement && (document.activeElement.getAttribute('data-sheet') || [...document.activeElement._cls][0]) });

(async () => {
  if (SHEETS.includes(scenario)) {
    const steps = [];
    const note = async name => { await settle(); steps.push(Object.assign({ step: name }, sheetState())) };
    const link = () => page.main.querySelector('a.row');
    await note('start');
    if (scenario === 'sheet') {
      const prevented = click(link()); await note('open');
      steps[steps.length - 1].prevented = prevented;
      click(sheetBody.querySelector('a.row')); await note('inside');
      click(back); await note('back');
      click(sheetBody.querySelector('a.row')); await note('inside again');
      click(closeBtn); await note('close');
      click(link()); await note('open again');
      const esc = { defaultPrevented: false, preventDefault() { this.defaultPrevented = true } };
      (dialog.listeners.cancel || []).forEach(f => f(esc)); await note('escape');
      steps[steps.length - 1].prevented = esc.defaultPrevented;
      click(link()); await settle();
      dialog.open = false;  // the browser closed it without asking
      (dialog.listeners.close || []).forEach(f => f({})); await note('closed by the browser');
    } else if (scenario === 'deeplink') {
      click(closeBtn); await note('close');
    } else if (scenario === 'sheetlive') {
      click(link()); await note('open');
      const old = page.main, f0 = fetched.filter(u => /[?&]frag=1/.test(u)).length;
      sources[0].l.flow({ data: 'v2' }); await note('changed');
      Object.assign(steps[steps.length - 1], { swapped: page.main !== old, lit,
        refilled: fetched.filter(u => /[?&]frag=1/.test(u)).length - f0 });
      ctx.HQApply(); await note('refreshed');
      steps[steps.length - 1].swapped = page.main !== old;
      click(closeBtn); await note('close');
      steps[steps.length - 1].focusInNewPage = document.activeElement === link();
    } else if (scenario === 'gone') {
      click(link()); await note('open');
      ctx.HQSheet.open('ask=' + '0'.repeat(16)); await note('ask');
    } else if (scenario === 'filter') {
      const chips = () => page.main.querySelectorAll('.hf').map(c => [c.getAttribute('data-f'), c.getAttribute('aria-current')]);
      const hist = () => page.main.querySelector('.hist').getAttribute('data-f');
      const prevented = click(page.main.querySelectorAll('.hf')[1]); await settle();
      steps.push({ step: 'tapped', prevented, filter: hist(), chips: chips() });
      await live('v2'); await settle();
      steps.push({ step: 'refreshed', filter: hist(), chips: chips() });
      click(page.main.querySelectorAll('.hf')[0]); await settle();
      steps.push({ step: 'all', filter: hist(), chips: chips() });
      steps.push({ step: 'lines', text: page.main.querySelector('.hist').textContent });
    } else if (scenario === 'lazy') {
      const q = () => page.main.querySelector('details');
      const opened = () => ({ step: '', open: q().open, text: q().textContent, loading: !!q().querySelector('.qload') });
      q().open = true; fire(listeners.document, 'toggle', { target: q() }); await settle();
      steps.push(Object.assign(opened(), { step: 'opened' }));
      await live('v2'); await settle();
      steps.push(Object.assign(opened(), { step: 'refreshed' }));
    } else if (scenario === 'order') {


      const ok = () => ({ ok: true, status: 200, text: () => Promise.resolve('PAGE'), headers: { get: () => null } });
      ctx.HQApply(); await settle();
      ctx.HQApply(); await settle();
      steps.push({ step: 'two changes', inFlight: pages.length, guard: typeof ctx.HQSwap });
      pages.shift()(ok()); await settle(); await settle();
      steps.push({ step: 'first answered', inFlight: pages.length });
    } else if (scenario === 'pagedraft') {

      const t = page.main.querySelector('#r-1'), f = page.main.querySelector('#f-1');
      t.value = 'typed'; f.files = ['photo.jpg'];
      await live('v2'); await settle(); await settle();
      const nt = page.main.querySelector('#r-1'), nf = page.main.querySelector('#f-1');
      steps.push({ step: 'redrawn', swapped: nt !== t, text: nt.value, picked: nf === f, files: nf.files.length });
    } else if (scenario.startsWith('itemlive')) {
      const t = page.main.querySelector('#r-1'), f = page.main.querySelector('#f-1');
      t.value = 'typed'; f.files = ['photo.jpg'];
      sources[0].l.flow({ data: 'v2' }); await settle();
      const nt = page.main.querySelector('#r-1'), nf = page.main.querySelector('#f-1');
      steps.push({step: 'closed', reloads, text: nt.value, picked: nf === f,
                  stillOpen: !!page.main.querySelector('form[action="/answer"]')});
    } else if (scenario === 'build') {

      document.body.dataset.build = 'b1'; const handed = []; ctx.HQBuild = v => handed.push(v);
      let reloaded = false;
      try { sources[0].l.build({ data: 'b2' }) } catch (e) { reloaded = /reloaded/.test(String(e)) }
      steps.push({ step: 'new build', handed, reloaded });
    } else if (scenario === 'calm') {


      const old = page.main, t = old.querySelector('#r-1');
      sources[0].l.flow({ data: 'v2' }); await settle(); await settle();
      steps.push({ step: 'changed', swapped: page.main !== old, lit });

      click(link()); await settle(); await settle();
      const frags = () => fetched.filter(u => /[?&]frag=1/.test(u)).length, f0 = frags();
      sources[0].l.flow({ data: 'v2' }); await settle(); await settle();
      steps.push({ step: 'dialog', swapped: page.main !== old, refilled: frags() - f0, lit });

      t.value = 'typed';
      ctx.HQApply(); sources[0].l.flow({ data: 'v2' }); await settle(); await settle(); await settle();
      const nt = page.main.querySelector('#r-1');
      steps.push({ step: 'tapped', swapped: page.main !== old, text: nt && nt.value, lit });
    } else if (scenario === 'same') {
      const old = page.main;
      await live('v2'); await settle();
      steps.push({ step: 'refreshed', swapped: page.main !== old, lit });
    }
    console.log(JSON.stringify({ steps, fetched, conditional, stored }));
    return;
  }
  const before = arrows();
  let expect = { src: lead.rect, dst: worker.rect };
  if (scenario === 'refresh') {
    expect = { src: lead.rect, dst: you.rect };
    clock += 1000;
    await live('v2');
    await settle();
  } else if (scenario === 'unfold' || scenario === 'fold') {
    desk.open = scenario === 'unfold';
    fire(listeners.document, 'toggle', { target: desk });
    flush();
    if (scenario === 'fold') expect = { src: head.rect, dst: head.rect };
  } else if (['resize', 'scroll', 'observe'].includes(scenario)) {
    worker.rect = [60, 400, 300, 44];
    if (scenario === 'observe') observers[0].f(); else fire(listeners.window, scenario, {});
    flush();
    expect = { src: lead.rect, dst: worker.rect };
  } else if (scenario === 'still') {
    writes = 0;
    fire(listeners.window, 'scroll', {});
    flush();
  } else if (scenario === 'others' || scenario === 'project') {
    expect = { src: lead.rect, dst: stand.rect };
  } else if (scenario === 'ask' || scenario === 'crowded' || scenario === 'nowhere') {
    expect = { src: lead.rect, dst: you.rect };
  } else if (scenario === 'collapsed') {
    expect = { src: head.rect, dst: head.rect };
  } else if (scenario === 'pickup' || view) {
    expect = { src: head.rect, dst: worker.rect };
  } else if (scenario === 'done') {
    expect = { src: worker.rect, dst: head.rect };
  } else if (scenario === 'past') {
    expect = { src: lead.rect, dst: far.rect };
  }
  const after = arrows();
  flush();  // the frames asked for: the dot that travels along a fresh arrow is placed in one
  console.log(JSON.stringify({ before, after, appends, expect, writes, observed: observers.map(o => o.seen), text: TEXT || null,
                               boxes: { head: head.rect, lead: lead.rect, worker: worker.rect, stand: stand && stand.rect },
                               dots: svg.querySelectorAll('.dotm').length }));
})();
