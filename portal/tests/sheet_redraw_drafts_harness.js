


const vm = require('node:vm');
const fs = require('node:fs');
const assert = require('node:assert/strict');

class El {
  constructor(tag, props = {}) { Object.assign(this, {tagName: tag, children: [], parentNode: null, value: '', files: null, handlers: {}}, props) }
  remove() { const p = this.parentNode; p.children.splice(p.children.indexOf(this), 1); this.parentNode = null }
  appendChild(c) { if (c.parentNode) c.remove(); c.parentNode = this; this.children.push(c); return c }
  get firstChild() { return this.children[0] || null }
  insertBefore(nw, old) { nw.parentNode = this; this.children.splice(this.children.indexOf(old), 0, nw) }
  addEventListener(name, f) { this.handlers[name] = f }
  removeEventListener(name, f) { if (this.handlers[name] === f) delete this.handlers[name] }
  replaceWith(node) { this.parentNode.replaceChild(node, this) }
  replaceChild(nw, old) { const i = this.children.indexOf(old); nw.parentNode = this; old.parentNode = null; this.children[i] = nw }
  set textContent(_) { for (const c of this.children) c.parentNode = null; this.children = [] }
  all() { return this.children.flatMap(c => [c, ...c.all()]) }
  querySelectorAll(sel) {
    return this.all().filter(x => sel.split(',').some(s => s === 'textarea[id]' ? x.tagName === 'TEXTAREA' && x.id :
      s === 'input[type=file][id]' ? x.tagName === 'INPUT' && x.type === 'file' && x.id :
      s === '.fs-body textarea' ? x.tagName === 'TEXTAREA' : s === '.fs-body input[type=file]' ? x.type === 'file' : false))
  }
  querySelector(sel) {
    if (sel.startsWith('#')) return this.all().find(x => x.id === sel.slice(1)) || null;
    if (sel === '[data-ack-receipt]' || sel === '[data-ask-closed]') return this.all().find(x => x.receipt) || null;
    if (sel === 'form[action="/ack"]') return this.all().find(x => x.action === '/ack') || null;
    if (sel === 'article.sheet') return this.all().find(x => x.cls === 'sheet') || null;
    return null
  }
  focus() {}
  contains() { return true }
}

const sheet = () => { const a = new El('ARTICLE', {cls: 'sheet'}), f = a.appendChild(new El('FORM', {action: '/answer'}));
  f.appendChild(new El('TEXTAREA', {id: 'r-a1'})); f.appendChild(new El('INPUT', {id: 'f-a1', type: 'file'}));
  a.appendChild(new El('FORM', {action: '/ack'})); a.appendChild(new El('FORM', {action: '/lower'})); return a };
const ackSheet = () => {
  const a = new El('ARTICLE', {cls: 'sheet'});
  a.appendChild(new El('DIV', {receipt: true})).appendChild(new El('FORM', {action: '/undo'}));
  return a
};
const picked = [{name: 'unsent-fixture.png'}];

function world(pathname, boxOf) {
  const fsBody = new El('DIV'), page = new El('DIV');
  const dialog = Object.assign(new El('DIALOG'), {open: true, showModal() {}, close() {}, addEventListener() {},
    querySelector(sel) { return sel === '.fs-body' ? fsBody : sel === '.fs-body form.sending' ? null : new El('X') },
    querySelectorAll(sel) { return fsBody.querySelectorAll(sel) }});
  const pending = [];
  let receipt = false;
  const ctx = {
    setTimeout, clearTimeout,
    window: {addEventListener() {}, fetch: true}, history: {state: null, replaceState() {}, pushState() {}},
    location: {hash: pathname === '/' ? '#ask=0123456789abcdef' : '', pathname, search: '', replace() { ctx.reloaded = true }},
    fetch: () => new Promise(r => pending.push(r)),
    DOMParser: class { parseFromString() { return {querySelector: () => receipt ? ackSheet() : sheet()} } },
    CustomEvent: class {}, sessionStorage: {getItem() { return null }, setItem() {}},
    document: {createElement: tag => new El(tag.toUpperCase()), body: {}, documentElement: {classList: {add() {}}}, activeElement: null,
      getElementById: id => id === 'fsheet' && pathname === '/' ? dialog : null,
      querySelector: sel => sel === '.sheetpage' ? page : null, querySelectorAll: () => [],
      addEventListener() {}, dispatchEvent() {}, contains: () => true},
  };
  ctx.window.fetch = ctx.fetch; ctx.window.history = ctx.history;
  vm.runInNewContext(fs.readFileSync(process.argv[2], 'utf8'), ctx);
  const box = boxOf === 'dialog' ? fsBody : page;
  const answer = (closed = false) => { receipt = closed; pending.shift()({ok: true, status: 200, text: async () => '<article class="sheet"></article>'});
                         return new Promise(r => setImmediate(r)) };
  return {ctx, box, answer, pending};
}

(async () => {
  for (const [where, path, redraw] of [['dialog', '/', w => w.ctx.window.HQSheet.refill(true)],
                                       ['page', '/item/0123456789abcdef', w => w.ctx.window.HQSheet.page()]]) {
    const w = world(path, where);
    if (where === 'dialog') await w.answer();          // the dialog opened
    w.box.textContent = ''; const before = sheet(); w.box.appendChild(before);
    const text = before.querySelector('#r-a1'), file = before.querySelector('#f-a1');
    text.value = 'my unsent reply'; file.files = picked;  // he types and picks, then taps Acknowledge (another form)
    redraw(w);
    await w.answer();
    assert(!w.ctx.reloaded, `${where}: reloaded, dropping the picture`);
    assert.notEqual(w.box.children[0], before, `${where}: not redrawn`);
    assert.equal(w.box.querySelector('#r-a1').value, 'my unsent reply', `${where}: the reply was dropped`);
    assert.equal(w.box.querySelector('#f-a1'), file, `${where}: the picked picture was dropped`);
    redraw(w);
    await w.answer(true);
    assert.equal(w.box.querySelector('#r-a1').value, 'my unsent reply', `${where}: the receipt dropped the draft`);
    assert.equal(w.box.querySelector('#f-a1'), file, `${where}: the receipt dropped the picture`);
    assert(w.box.querySelector('[data-ack-receipt]').all().some(x => x.action === '/undo'), `${where}: no Undo`);
    assert(!w.box.all().some(x => ['/answer', '/ack', '/lower'].includes(x.action)), `${where}: a stale ask form remains`);
    const textInReceipt = w.box.querySelector('#r-a1');
    textInReceipt.value = '';
    file.files = [];
    textInReceipt.parentNode.handlers.change();
    assert(!w.box.querySelector('#r-a1'), `${where}: the cleared draft remained`);
  }
  const w = world('/', 'dialog');
  await w.answer();
  w.box.querySelector('#r-a1').value = 'first ask';
  const firstFile = w.box.querySelector('#f-a1');
  firstFile.files = picked;
  w.ctx.window.HQSheet.open('ask=fedcba9876543210');
  await w.answer();
  assert.equal(w.box.querySelector('#r-a1').value, '', 'draft from first ask appeared on second ask');
  assert.notEqual(w.box.querySelector('#f-a1'), firstFile, 'file from first ask appeared on second ask');
  assert(w.ctx.window.HQSheet.hasParkedDrafts(), 'reload guard cannot see parked work');
  w.ctx.window.HQSheet.close();
  w.ctx.window.HQSheet.open('ask=0123456789abcdef');
  await w.answer();
  assert.equal(w.box.querySelector('#r-a1').value, 'first ask');
  assert.equal(w.box.querySelector('#f-a1'), firstFile, 'switching away discarded the first ask’s picked file');
  assert.equal(firstFile.files, picked);
  assert(!w.ctx.window.HQSheet.hasParkedDrafts(), 'draft still counted as parked after it returned');

  const before = new El('SECTION');
  before.appendChild(new El('TEXTAREA', {id: 'dt-1', value: 'old title', defaultValue: 'old title', dataset: {reminderText: ''}}));
  before.appendChild(new El('TEXTAREA', {id: 'dt-2', value: 'my unsent edit', defaultValue: 'old title', dataset: {reminderText: ''}}));
  w.box.appendChild(before);
  const after = new El('SECTION');
  after.appendChild(new El('TEXTAREA', {id: 'dt-1', value: 'new title', defaultValue: 'new title', dataset: {reminderText: ''}}));
  after.appendChild(new El('TEXTAREA', {id: 'dt-2', value: 'new title', defaultValue: 'new title', dataset: {reminderText: ''}}));
  await w.ctx.window.HQSwap({view: 'reminders', get: () => ({text: ''}), at: {over: before}, pick: () => after});
  assert.equal(after.querySelector('#dt-1').value, 'new title', 'unchanged prefilled text masked the correction');
  assert.equal(after.querySelector('#dt-2').value, 'my unsent edit', 'an unsent reminder edit was lost');
  console.log('ok');
})().catch(err => { console.error(err); process.exitCode = 1 });
