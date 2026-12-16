// node --test /opt/demo/Software/demo-workspace/links/tests/
import { test } from "node:test";
import assert from "node:assert/strict";
import { empty, current, visit, step, jump, prune, rows, revive, ago, CAP } from "../session-link/history.js";

const all = () => true;
// Visits each address a minute apart, so none counts as passed through.
function walk(addresses, h = empty(), start = 0) {
  return addresses.reduce((acc, a, i) => visit(acc, a, start + (i + 1) * 60_000), h);
}
const list = (h) => h.entries.map((e) => e.address);

test("visits build the list and the last one is current", () => {
  const h = walk(["a", "b", "c"]);
  assert.deepEqual(list(h), ["a", "b", "c"]);
  assert.equal(current(h), "c");
});

test("showing the current terminal again adds nothing", () => {
  const h = walk(["a", "b", "b", "b"]);
  assert.deepEqual(list(h), ["a", "b"]);
});

test("back and forward move through the list without adding to it", () => {
  let h = walk(["a", "b", "c"]);
  let r = step(h, -1, all, 1e6);
  assert.equal(r.target, "b");
  r = step(r.history, -1, all, 2e6);
  assert.equal(r.target, "a");
  r = step(r.history, 1, all, 3e6);
  assert.equal(r.target, "b");
  assert.deepEqual(list(r.history), ["a", "b", "c"]);
  assert.equal(current(r.history), "b");
});

test("the focus change a back causes is not a new visit", () => {
  const h = walk(["a", "b"]);
  const { history, target } = step(h, -1, all, 1e6);
  // The tracker then sees the window show `target`: same as current, no change.
  assert.equal(visit(history, target, 1e6 + 5), history);
});

test("at either end there is nowhere to go", () => {
  const h = walk(["a", "b"]);
  assert.equal(step(h, 1, all, 1e6).target, null);
  const first = step(h, -1, all, 1e6).history;
  assert.equal(step(first, -1, all, 2e6).target, null);
  assert.equal(step(empty(), -1, all, 1).target, null);
});

test("a new visit after going back drops the forward entries", () => {
  let h = walk(["a", "b", "c"]);
  h = step(h, -1, all, 1e6).history;
  h = step(h, -1, all, 2e6).history; // at a
  h = visit(h, "d", 3e6);
  assert.deepEqual(list(h), ["a", "d"]);
  assert.equal(step(h, 1, all, 4e6).target, null);
  assert.equal(step(h, -1, all, 4e6).target, "a");
});

test("back skips terminals that are gone and ones equal to the current", () => {
  const h = walk(["a", "x", "b", "a"]);
  const alive = (t) => t !== "x";
  assert.equal(step(h, -1, alive, 1e6).target, "b");
  const atB = step(h, -1, alive, 1e6).history;
  assert.equal(step(atB, -1, alive, 2e6).target, "a");
  const h2 = walk(["a", "x"]);
  // From a dead current terminal, back still finds a live one.
  assert.equal(step(h2, -1, alive, 1e6).target, "a");
});

test("a terminal passed through within a second is replaced, not kept", () => {
  let h = walk(["a"]);
  h = visit(h, "b", 200_000);
  h = visit(h, "c", 200_400); // b shown for 0.4 s
  assert.deepEqual(list(h), ["a", "c"]);
  h = visit(h, "a", 200_700); // c shown 0.3 s and back to a: just a
  assert.deepEqual(list(h), ["a"]);
});

test("an entry reached by back is never replaced as passed through", () => {
  let h = walk(["a", "b"]);
  h = step(h, -1, all, 500_000).history; // at a, by back
  h = visit(h, "c", 500_100);
  assert.deepEqual(list(h), ["a", "c"]);
});

test("the list keeps the newest CAP entries", () => {
  const addresses = Array.from({ length: CAP + 25 }, (_, i) => `t${i}`);
  const h = walk(addresses);
  assert.equal(h.entries.length, CAP);
  assert.equal(h.entries[0].address, "t25");
  assert.equal(current(h), `t${CAP + 24}`);
});

test("prune drops gone terminals, merges new neighbours and keeps the current", () => {
  let h = walk(["a", "x", "a", "b", "y", "c"]);
  h = step(h, -1, all, 1e7).history; // current: y
  h = step(h, -1, all, 1e7 + 1).history; // current: b
  const p = prune(h, (t) => t === "x" || t === "y");
  assert.deepEqual(list(p), ["a", "b", "c"]);
  assert.equal(current(p), "b");
  // The current one gone: the one before it is current.
  const q = prune(walk(["a", "b", "c"]), (t) => t === "c");
  assert.equal(current(q), "b");
  assert.equal(prune(q, () => false), q);
  assert.equal(current(prune(walk(["a"]), () => true)), null);
});

test("history rows: newest first, once per terminal, live only, marked by place", () => {
  let h = walk(["a", "b", "a", "c", "d"]);
  h = step(h, -1, all, 1e7).history; // current: c
  const r = rows(h, (t) => t !== "b");
  assert.deepEqual(r.map((x) => [x.address, x.where]), [["d", "forward"], ["c", "now"], ["a", "back"]]);
  assert.equal(r[2].index, 2);
});

test("picking a row shows it without changing the list", () => {
  const h = walk(["a", "b", "c"]);
  const p = jump(h, 0, 9e6);
  assert.equal(current(p), "a");
  assert.deepEqual(list(p), ["a", "b", "c"]);
  assert.equal(step(p, 1, all, 9e6 + 1).target, "b");
});

test("revive accepts a stored history and rejects anything else", () => {
  const h = walk(["a", "b"]);
  const back = revive(JSON.parse(JSON.stringify(h)));
  assert.deepEqual(list(back), ["a", "b"]);
  assert.equal(current(back), "b");
  for (const bad of [null, "x", {}, { entries: "no", index: 0 }]) assert.deepEqual(revive(bad), empty());
  assert.equal(revive({ entries: [{ address: "a", at: 1 }], index: 7 }).index, 0);
});

test("ago reads as people say it", () => {
  assert.equal(ago(0, 3_000), "just now");
  assert.equal(ago(0, 45_000), "45s ago");
  assert.equal(ago(0, 5 * 60_000), "5m ago");
  assert.equal(ago(0, 3 * 3600_000), "3h ago");
  assert.equal(ago(0, 2 * 86400_000), "2d ago");
});
