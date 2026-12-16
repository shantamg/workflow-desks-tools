// Remembers every terminal the window shows, however it got there, and takes
// the back, forward and history commands (keys.json and the palette send them
// as session-link.back / .forward / .history). Lives in a 1 px block of the
// flow layout: Herdr redraws it whenever focus changes, so it never polls.
// The list survives restarts in this copy's localStorage.
import { div } from "gpui-kit";
import { focused, layout, terminals, machines, openOverlay, notify, nextCommand, checking } from "herdr";
import * as H from "./history.js";
import { show } from "./resolve.js";

const KEY = "history";

// The copy in the layout, so the History… dialog (another copy of this mod,
// sharing this module) can read its list and pick through it.
export const live = { tracker: null };

// In a layout with an agent block (flow), the terminal you look at is the one
// that block shows; elsewhere it is the focused terminal.
function hasAgentBlock(node) {
  if (!node || typeof node !== "object") return false;
  if (node.content?.agent) return true;
  return [...(node.children ?? []), ...(node.floating ?? [])].some(hasAgentBlock);
}

function viewed() {
  const f = focused();
  if (!f) return null;
  return hasAgentBlock(layout()) ? f.agent : f.shown ?? f.terminal;
}

const machineOf = (address) => (address.includes("/") ? address.slice(0, address.lastIndexOf("/")) : null);

export function liveAddresses() {
  return new Set(terminals().filter((t) => t.state === "live" && typeof t.address === "string").map((t) => t.address));
}

export class Tracker {
  constructor(_props, cx) {
    this.h = H.empty();
    this.seen = null;
    if (checking()) return;
    try {
      this.h = H.revive(JSON.parse(localStorage.getItem(KEY) ?? "null"));
    } catch {}
    live.tracker = this;
    cx.spawn(async (cx) => {
      for (;;) {
        this.command(await nextCommand());
        cx.notify();
      }
    });
  }

  render() {
    const now = checking() ? null : viewed();
    if (now && now !== this.seen) {
      this.seen = now;
      this.update(H.visit(this.h, now, Date.now()));
    }
    return div().id("session-history");
  }

  update(h) {
    if (h === this.h) return;
    this.h = h;
    localStorage.setItem(KEY, JSON.stringify({ entries: h.entries, index: h.index }));
  }

  // Gone for good: not running, on a machine this window can see. A terminal
  // on a machine that is offline is only skipped, not forgotten.
  forget() {
    const alive = liveAddresses();
    const ready = new Map(machines().map((m) => [m.name ?? null, m.layout]));
    this.update(H.prune(this.h, (a) => !alive.has(a) && ready.get(machineOf(a)) !== "unavailable" && ready.get(machineOf(a)) !== "loading"));
    return alive;
  }

  move(dir) {
    const alive = this.forget();
    const { history, target } = H.step(this.h, dir, (a) => alive.has(a), Date.now());
    if (!target) {
      notify({ title: dir < 0 ? "No earlier terminal in history" : "No later terminal in history", level: "info", timeout: 2000 });
      return;
    }
    this.update(history);
    show({ address: target });
  }

  // From History…: show the entry at `index` (if it still names `address`).
  pick(index, address) {
    let j = this.h.entries[index]?.address === address ? index : this.h.entries.map((e) => e.address).lastIndexOf(address);
    if (j >= 0 && j !== this.h.index) this.update(H.jump(this.h, j, Date.now()));
    show({ address });
  }

  rows() {
    const alive = this.forget();
    return H.rows(this.h, (a) => alive.has(a));
  }

  command(c) {
    if (c === "back") this.move(-1);
    else if (c === "forward") this.move(1);
    else if (c === "history") openOverlay({ mod: "session-link", kind: "dialog", props: { part: "history" }, width: 640, height: 0.6 });
  }
}
