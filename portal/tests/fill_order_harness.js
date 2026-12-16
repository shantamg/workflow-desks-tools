



const vm = require('node:vm');
const fs = require('node:fs');
const assert = require('node:assert/strict');

class El {
  constructor(tag, props = {}) { Object.assign(this, {tagName: tag, children: [], parentNode: null, value: '', text: ''}, props) }
  appendChild(c) { c.parentNode = this; this.children.push(c); return c }
  set textContent(t) { for (const c of this.children) c.parentNode = null; this.children = []; this.text = t }
  get textContent() { return this.text + this.children.map(c => c.textContent).join('') }
  get firstChild() { return this.children[0] || null }
  all() { return this.children.flatMap(c => [c, ...c.all()]) }
  querySelectorAll() { return [] }
  querySelector(sel) { return sel.startsWith('#') ? this.all().find(x => x.id === sel.slice(1)) || null : null }
  addEventListener(t, f) { (this.l = this.l || {})[t] = f }
  focus() {}
  contains() { return true }
}
const answer = t => ({ok: true, status: 200, text: async () => t});
const failed = {ok: false, status: 503, text: async () => 'busy'};
const settle = () => new Promise(r => setImmediate(r));

function world(pathname, opts = {}) {
  const on = {}, listen = (t, f) => (on[t] = on[t] || []).push(f);
  const fsBody = new El('DIV'), page = new El('DIV'), out = new El('DIV');
  const form = new El('FORM'), sq = new El('INPUT', {id: 'sq', form});
  const dialog = Object.assign(new El('DIALOG'), {open: false, showModal() { this.open = true }, close() { this.open = false },
    querySelector(sel) { return sel === '.fs-body' ? fsBody : sel === '.fs-body form.sending' ? null : new El('X') },
    querySelectorAll() { return [] }});
  const held = [], timers = [];
  const ctx = {
    window: {addEventListener: listen}, history: {state: null, length: 2, replaceState() {}, pushState(s) { this.state = s }, go() {},
      back() { ctx.wentBack = true }},
    location: {hash: opts.hash || '', pathname, search: '', origin: 'https://hq.test', href: 'https://hq.test' + pathname, replace() { ctx.reloaded = true }},
    URL,
    fetch: () => new Promise(r => held.push(r)),

    DOMParser: class { parseFromString(t) { const a = new El('ARTICLE', {text: t});
      return {querySelector: s => (s === 'article.sheet' || s === '.sresults' || s === '.sempty') ? a : null} } },
    CustomEvent: class {},
    sessionStorage: opts.storage ? {getItem: k => opts.storage.has(k) ? opts.storage.get(k) : null, setItem: (k, v) => opts.storage.set(k, String(v))}
                                 : {getItem() { return null }, setItem() {}},

    setTimeout: (f, ms) => { if (ms >= 5000 || opts.later && ms) { timers.push(f); return timers.length } f(); return 0 },
    clearTimeout: id => { if (id) timers[id - 1] = null },
    document: {body: new El('BODY'), documentElement: {classList: {add() {}}}, activeElement: null,
      getElementById: id => ({fsheet: pathname === '/' ? dialog : null, sq, sout: out, 'search-sheet': opts.search || null})[id] || null,
      querySelector: sel => sel === '.sheetpage' && pathname !== '/' ? page : null,
      querySelectorAll: sel => sel === 'dialog[open]' && dialog.open ? [dialog] : [],
      addEventListener: listen, dispatchEvent() {}, contains: () => true, createElement: t => new El(t),
      referrer: opts.referrer || ''},
  };
  ctx.window.fetch = ctx.fetch; ctx.window.history = ctx.history;
  vm.runInNewContext(fs.readFileSync(process.argv[2], 'utf8'), ctx);
  return {ctx, held, fsBody, page, out, sq, form, dialog, fire: (t, ev) => (on[t] || []).forEach(f => f(ev)),
    tick: () => timers.splice(0).forEach(f => f && f())};
}
async function outOfOrder(w, start) {
  start(); start();
  w.held[1](answer('newer')); await settle(); await settle();
  w.held[0](answer('older')); await settle(); await settle();
}

(async () => {

  let w = world('/');
  w.ctx.window.HQSheet.open('ask=0123456789abcdef', null);
  w.held.shift()(answer('opened')); await settle(); await settle();
  await outOfOrder(w, () => w.ctx.window.HQSheet.refill(true));
  assert.equal(w.fsBody.textContent, 'newer', 'dialog: the older redraw won');

  w = world('/item/0123456789abcdef');
  await outOfOrder(w, () => w.ctx.window.HQSheet.page());
  assert.equal(w.page.textContent, 'newer', "item page: the older redraw won");
  assert(!w.ctx.reloaded);

  w = world('/');
  let q = 0;
  await outOfOrder(w, () => { w.sq.value = ++q === 1 ? 'gate' : 'gate fix'; w.form.l.submit({preventDefault() {}}) });
  assert.equal(w.out.textContent, 'newer', 'search: the older query won');

  w = world('/');
  w.ctx.window.HQSheet.open('ask=0123456789abcdef', null);       // its first fetch is slow...
  w.ctx.window.HQSheet.refill(true);                              // ...a redraw is asked for meanwhile
  w.held[1](answer('newer')); await settle(); await settle();
  w.held[0](failed); await settle(); await settle();
  assert.equal(w.fsBody.textContent, 'newer', 'dialog: a late failure undid the newer draw');
  assert.equal(w.ctx.location.href, 'https://hq.test/', 'dialog: a late failure navigated away');
  w = world('/item/0123456789abcdef');
  w.ctx.window.HQSheet.page(); w.ctx.window.HQSheet.page();
  w.held[1](answer('newer')); await settle(); await settle();
  w.held[0](failed); await settle(); await settle();
  assert(!w.ctx.reloaded, 'item page: a late failure reloaded it');
  assert.equal(w.page.textContent, 'newer');

  w = world('/');
  w.ctx.window.HQSheet.open('ask=0123456789abcdef', null);
  w.held.shift()(answer('first item, its buttons')); await settle(); await settle();
  w.ctx.window.HQSheet.open('ask=fedcba9876543210', null);
  assert(!w.fsBody.textContent.includes('first item'), 'dialog: the previous item stayed actionable while the next loaded');
  w.held.shift()(answer('second item')); await settle(); await settle();
  assert.equal(w.fsBody.textContent, 'second item');

  w = world('/');
  w.sq.value = 'gate'; w.form.l.submit({preventDefault() {}});
  w.sq.value = ''; w.form.l.submit({preventDefault() {}});
  w.held[0](answer('stale results')); await settle(); await settle();
  assert.equal(w.out.textContent, '', 'search: results came back after it was cleared');

  w = world('/');
  w.sq.value = 'gate'; w.form.l.submit({preventDefault() {}});
  w.held.shift()(answer('gate results')); await settle(); await settle();
  w.sq.value = 'gate fix'; w.form.l.submit({preventDefault() {}});
  w.sq.value = 'gate'; w.form.l.submit({preventDefault() {}});
  w.held.shift()(answer('gate fix results')); await settle(); await settle();
  assert.equal(w.out.textContent, 'gate results', 'search: the box says one query and the results another');

  w = world('/');
  w.sq.value = 'gate'; w.form.l.submit({preventDefault() {}});
  w.held.shift()(answer('gate results')); await settle(); await settle();
  w.sq.value = 'gate fix'; w.form.l.submit({preventDefault() {}});
  w.held.shift()(failed); await settle(); await settle();
  assert(w.out.textContent.includes('Search did not answer'), 'search: the failure note was not drawn');
  w.sq.value = 'gate'; w.form.l.submit({preventDefault() {}});
  assert.equal(w.held.length, 1, 'search: back to a query after a failure was taken from the cache, not asked again');
  w.held.shift()(answer('gate results')); await settle(); await settle();
  assert.equal(w.out.textContent, 'gate results');

  w = world('/', {later: true});
  const type = v => { w.sq.value = v; w.sq.l.input({}) };
  type('gate'); w.tick(); w.held.shift()(answer('gate results')); await settle(); await settle();
  type('gate fix'); w.tick();                                     // asked: on its way
  type('gate');                                                   // back, before the debounce fires
  w.held.shift()(answer('gate fix results')); await settle(); await settle();
  assert.equal(w.out.textContent, 'gate results', 'search: a query he typed away from drew under the box');
  w.tick(); await settle(); await settle();
  assert.equal(w.out.textContent, 'gate results');

  w = world('/');
  w.sq.value = 'gate'; w.form.l.submit({preventDefault() {}});
  w.held.shift()(answer('gate results')); await settle(); await settle();
  w.sq.value = 'gate'; w.form.l.submit({preventDefault() {}});
  assert.equal(w.held.length, 1, 'search: Enter on the shown query served the old results');
  w.held.shift()(answer('gate results, now')); await settle(); await settle();
  assert.equal(w.out.textContent, 'gate results, now');
  const searchSheet = {open: true};
  w = world('/', {search: searchSheet});
  w.sq.value = 'gate'; w.form.l.submit({preventDefault() {}});
  w.held.shift()(answer('gate: open')); await settle(); await settle();
  w.ctx.window.HQSheet.open('ask=0123456789abcdef', null);       // a result, opened over Search, answered there
  w.held.shift()(answer('the item')); await settle(); await settle();
  w.ctx.history.go = () => { w.ctx.history.state = null; w.ctx.location.hash = ''; w.fire('popstate', {}) };  // Back, as a browser
  w.ctx.window.HQSheet.close();
  assert(!w.dialog.open);
  assert.equal(w.held.length, 1, 'search: closing the item left its old results under it');
  w.held.shift()(answer('gate: answered')); await settle(); await settle();
  assert.equal(w.out.textContent, 'gate: answered');

  w = world('/item/0123456789abcdef', {later: true});
  const typed = new El('TEXTAREA', {id: 'r-1', value: 'my unsent answer'});
  w.page.appendChild(typed);
  w.page.querySelectorAll = sel => /textarea\[id\]/.test(sel) ? [typed] : [];
  w.ctx.window.HQSheet.page();
  w.held.shift()(failed); await settle(); await settle();
  assert(!w.ctx.reloaded, 'item page: a failed refresh reloaded over an unsent answer');
  w.tick();                                                       // tried again later
  assert.equal(w.held.length, 1, 'item page: the failed refresh was not tried again');
  w.held.shift()(answer('the item, now')); await settle(); await settle();
  assert(w.page.textContent.includes('the item, now'));
  w = world('/item/0123456789abcdef');                            // an empty page also retries in place
  w.ctx.window.HQSheet.page(); w.held.shift()(failed); await settle(); await settle();
  assert(!w.ctx.reloaded);
  w.tick();
  assert.equal(w.held.length, 1);


  const storage = new Map(), KEY = '#ask=0123456789abcdef';
  w = world('/', {storage, hash: KEY});
  w.held.shift()(answer('the item')); await settle(); await settle();
  assert(w.dialog.open, 'the dialog did not open from the address');
  w.fsBody.scrollTop = 240;
  w.fire('pagehide', {});                                          // he taps a document link
  w = world('/', {storage, hash: KEY});                            // ...and Back
  assert(w.dialog.open, 'Back did not reopen the dialog');
  w.held.shift()(answer('the item')); await settle(); await settle();
  assert.equal(w.fsBody.textContent, 'the item');
  assert.equal(w.fsBody.scrollTop, 240, 'Back lost his place in the item');
  w.fsBody.scrollTop = 0; w.ctx.window.HQSheet.refill(true);       // spent: a later redraw does not jump back there
  w.held.shift()(answer('the item')); await settle(); await settle();
  assert.equal(w.fsBody.scrollTop, 0);

  w = world('/'); w.dialog.open = true;
  const search = {tagName: 'DIALOG'};
  w.ctx.document.activeElement = {closest: s => s === 'dialog[open]' ? search : null};
  assert.equal(w.ctx.window.HQLayer(), search, 'the viewer would open under the dialog he is in');
  w.ctx.document.activeElement = null;
  assert.equal(w.ctx.window.HQLayer(), w.dialog);

  w = world('/', {hash: KEY});
  let focused = null;
  const topic = {tagName: 'DETAILS', open: false, parentNode: null};   // a folded Queue topic: its row cannot take focus
  const row = {getAttribute: k => k === 'data-sheet' ? 'ask=0123456789abcdef' : null, parentNode: {tagName: 'LI', parentNode: topic},
               focus() { focused = topic.open ? 'row' : 'nothing (folded)' }};
  w.ctx.document.querySelectorAll = sel => sel === 'main a[data-sheet]' ? [row] : sel === 'dialog[open]' && w.dialog.open ? [w.dialog] : [];
  w.held.shift()(answer('the item')); await settle(); await settle();
  w.ctx.window.HQSheet.close();
  assert.equal(focused, 'row', 'closing an item opened from the address left focus nowhere');

  w = world('/');
  let wentBack = 0;
  w.ctx.history.go = () => { wentBack++ };
  w.ctx.history.replaceState = s => { w.ctx.history.state = s };
  w.ctx.window.HQSheet.open('ask=0123456789abcdef', null, true);
  w.held.shift()(answer('the item')); await settle(); await settle();
  w.ctx.window.HQSheet.close();
  assert.equal(wentBack, 0, 'closing a cold old link left the portal (history.go)');
  assert(!w.dialog.open, 'closing a cold old link did not close it');

  const close = {getAttribute: k => k === 'data-back' ? 'any' : null, href: '/item/0123456789abcdef'};
  const tap = w => { let stopped = false; w.fire('click', {button: 0, target: {closest: s => s === 'a[data-back]' ? close : null},
    preventDefault() { stopped = true }}); return stopped };
  w = world('/doc/plan.md', {referrer: 'https://hq.test/flow'});
  assert(tap(w) && w.ctx.wentBack, "a document's Close did not go Back");
  w = world('/doc/plan.md', {referrer: 'https://elsewhere.test/'});
  assert(!tap(w) && !w.ctx.wentBack, 'Close went Back to another site');
  console.log('ok');
})().catch(err => { console.error(err); process.exitCode = 1 });
