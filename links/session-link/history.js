// The terminals you looked at, kept like a browser's back/forward list.
// Pure: every function takes a history and returns a new one; nothing here
// talks to Herdr, so node can test it (history.test.mjs).
//
// A history is { entries: [{ address, at }], index, since, by }:
// - address: the app's terminal address ("t5p" on this Mac, "model-node/t6x" elsewhere)
// - at: ms since the epoch when that entry was last shown
// - index: the entry shown now (-1 when empty)
// - since / by: when the current entry was reached, and how ("visit" or "step");
//   a visit left within SETTLE_MS was only passed through and gets replaced.

export const CAP = 200;
export const SETTLE_MS = 1000;

export function empty() {
  return { entries: [], index: -1, since: 0, by: "step" };
}

export function current(h) {
  return h.entries[h.index]?.address ?? null;
}

// Something other than back/forward showed `address`: entries after the
// current one go, as in a browser. Showing the current one again changes
// nothing. A current entry that was itself a visit shown for less than
// `settle` ms is replaced, so stepping through cards leaves one entry.
export function visit(h, address, at, { cap = CAP, settle = SETTLE_MS } = {}) {
  if (!address || address === current(h)) return h;
  let entries = h.entries.slice(0, h.index + 1);
  if (h.by === "visit" && entries.length && at - h.since < settle) entries.pop();
  if (entries.at(-1)?.address === address) entries[entries.length - 1] = { address, at };
  else entries.push({ address, at });
  if (entries.length > cap) entries = entries.slice(entries.length - cap);
  return { entries, index: entries.length - 1, since: at, by: "visit" };
}

// Back (dir -1) or forward (dir 1) to the nearest entry that is a different
// terminal and still `alive`. { history, target }: target null when there is none.
export function step(h, dir, alive, at) {
  const here = current(h);
  for (let j = h.index + dir; j >= 0 && j < h.entries.length; j += dir) {
    const e = h.entries[j];
    if (e.address !== here && alive(e.address)) return { history: jump(h, j, at), target: e.address };
  }
  return { history: h, target: null };
}

// Shows entry j without changing the list (picking from History…).
export function jump(h, j, at) {
  const entries = h.entries.slice();
  entries[j] = { ...entries[j], at };
  return { entries, index: j, since: at, by: "step" };
}

// Drops entries whose terminal is `gone` for good, then merges neighbours
// that became the same terminal. The current entry stays current; if it went,
// the entry before it becomes current.
export function prune(h, gone) {
  const entries = [];
  let index = -1;
  h.entries.forEach((e, i) => {
    if (!gone(e.address)) {
      const last = entries.at(-1);
      if (last?.address === e.address) entries[entries.length - 1] = last.at >= e.at ? last : e;
      else entries.push(e);
    }
    if (i === h.index) index = entries.length - 1;
  });
  if (entries.length === h.entries.length) return h;
  return { ...h, entries, index: entries.length ? Math.max(index, 0) : -1 };
}

// What History… lists: one row per live terminal, at its latest place in the
// list, newest place first. { address, at, index, where: "back" | "now" | "forward" }.
export function rows(h, alive) {
  const seen = new Set();
  const out = [];
  for (let j = h.entries.length - 1; j >= 0; j--) {
    const e = h.entries[j];
    if (seen.has(e.address) || !alive(e.address)) continue;
    seen.add(e.address);
    out.push({ ...e, index: j, where: j === h.index ? "now" : j > h.index ? "forward" : "back" });
  }
  return out;
}

// A history read back from storage, or an empty one if it isn't one.
export function revive(value) {
  const ok = value && Array.isArray(value.entries) && Number.isInteger(value.index);
  if (!ok) return empty();
  const entries = value.entries.filter((e) => e && typeof e.address === "string" && e.address && Number.isFinite(e.at)).slice(-CAP);
  const index = entries.length ? Math.min(Math.max(value.index, 0), entries.length - 1) : -1;
  return { entries, index, since: 0, by: "step" };
}

// "just now", "40s ago", "5m ago", "3h ago", "2d ago".
export function ago(at, now) {
  const s = Math.max(0, Math.round((now - at) / 1000));
  if (s < 10) return "just now";
  if (s < 60) return `${s}s ago`;
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return `${Math.floor(s / 86400)}d ago`;
}
