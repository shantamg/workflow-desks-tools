

const vm = require('node:vm');
const fs = require('node:fs');
const assert = require('node:assert/strict');

const draft = {type: 'textarea', value: ''};
const attached = [draft];
const body = {
  scrollTop: 0,
  querySelectorAll: () => [],
  set textContent(value) { attached.length = 0 },
  appendChild(node) { attached.push(node) },
};
const dialog = {
  open: true,
  querySelector(sel) {
    if (sel === '.fs-body') return body;
    if (sel === '.fs-back') return {};
    if (sel === '.fs-body form.sending') return null;
    throw new Error(sel);
  },
  querySelectorAll: () => attached.filter(node => node === draft),
  contains: () => true,
  addEventListener() {},
};
const dom = {
  contains: () => true,
  body: {},
  documentElement: {classList: {add() {}}},
  getElementById: id => id === 'fsheet' ? dialog : null,
  querySelectorAll: () => [],
  addEventListener() {},
  dispatchEvent() {},
};
const pending = [];
const window = {addEventListener() {}};
const fresh = {};
const ctx = {
  setTimeout, clearTimeout,
  window, document: dom, history: {},
  location: {hash: '#ask=0123456789abcdef', pathname: '/flow', search: ''},
  fetch: () => new Promise(resolve => pending.push(resolve)),
  DOMParser: class { parseFromString() { return {querySelector: () => fresh} } },
  CustomEvent: class {},
};
vm.runInNewContext(fs.readFileSync(process.argv[2], 'utf8'), ctx);
function resolveFetch() {
  pending.shift()({ok: true, text: async () => '<article></article>'});
  return new Promise(resolve => setImmediate(resolve));
}
(async () => {
  await resolveFetch();
  attached.splice(0, attached.length, draft);
  window.HQSheet.refill(false);
  draft.value = 'Unsaved owner reply';
  await resolveFetch();
  console.log('Draft still attached after an in-flight refresh?', attached.includes(draft));
  assert(attached.includes(draft), 'refresh response detached the textarea after typing began');
})().catch(err => { console.error(err); process.exitCode = 1 });
