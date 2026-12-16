// Turns a session reference into a live terminal and shows it.
// A reference is `machine/id` (or a terminal name in place of the id), written
// plain or as herdr://machine/id or https://herdr.invalid/machine/id. "mac",
// "local" and "localhost" mean this computer. A bare id or name is used only
// when exactly one live terminal on any machine answers to it.
import { terminals, agents, panes, spaces, machines, hc, run, notify } from "herdr";

const LOCAL = new Set(["mac", "local", "localhost", "this", "here"]);
const PREFIX = /^(?:herdr:\/\/|https?:\/\/herdr\.invalid\/)/i;

export function isRefLink(text) {
  return PREFIX.test(String(text ?? "").trim());
}

// { machine, id } with machine null for this computer and undefined when the
// reference names none; null when the text is not a reference.
export function parseRef(text) {
  let s = String(text ?? "").trim().replace(PREFIX, "").replace(/[?#].*$/, "");
  try { s = decodeURIComponent(s); } catch {}
  const parts = s.split("/").filter(Boolean);
  if (parts.length === 1) return { machine: undefined, id: parts[0] };
  if (parts.length === 2) return { machine: LOCAL.has(parts[0].toLowerCase()) ? null : parts[0], id: parts[1] };
  return null;
}

let hostNames = null;
// Machine names Herdr uses, also reachable by the machine's own host name
// (what `hostname -s` prints there), so a remote script can name itself.
async function machineName(given) {
  if (given === null || given === undefined) return given;
  if (machines().some((m) => m.name === given)) return given;
  if (!hostNames) {
    hostNames = {};
    try {
      const r = await hc(["machine", "ls", "--json"]);
      for (const m of JSON.parse(r.stdout).machines ?? []) if (m.host) hostNames[m.host.toLowerCase()] = m.name;
    } catch {}
  }
  return hostNames[given.toLowerCase()] ?? given;
}

const machineOf = (address) => (address.includes("/") ? address.slice(0, address.lastIndexOf("/")) : null);
const idOf = (address) => address.slice(address.lastIndexOf("/") + 1);

export function label(address) {
  return machineOf(address) ? address : `mac/${address}`;
}

// { terminal } for one live match, else { problem } in words for a toast.
export async function resolve(ref) {
  const live = terminals().filter((t) => t.state === "live" && typeof t.address === "string");
  const answers = (t) => idOf(t.address) === ref.id || t.name === ref.id;
  let found;
  let asked;
  if (ref.machine === undefined) {
    found = live.filter(answers);
    asked = ref.id;
  } else {
    const machine = await machineName(ref.machine);
    found = live.filter((t) => machineOf(t.address) === machine && answers(t));
    asked = machine ? `${machine}/${ref.id}` : `mac/${ref.id}`;
  }
  if (found.length === 1) return { terminal: found[0] };
  if (found.length > 1) {
    return { problem: `${asked} matches ${found.length} terminals (${found.slice(0, 4).map((t) => label(t.address)).join(", ")}). Use machine/id.` };
  }
  return { problem: await notLive(asked, ref) };
}

async function notLive(asked, ref) {
  try {
    const r = await hc(["ls", "--all", "--json"]);
    const all = JSON.parse(r.stdout).terminals ?? [];
    const gone = all.find((t) => t.address === asked.replace(/^mac\//, "") || (ref.machine === undefined && idOf(t.address) === ref.id));
    if (gone) return `${asked}${gone.name ? ` (${gone.name})` : ""} has finished; its terminal is no longer running.`;
  } catch {}
  return `${asked} is not a live terminal on this window's machines.`;
}

// "Space / tab" for a terminal: its own report, else its pane's tab, else its parent's.
export function where(t) {
  if (t.where) return t.where;
  const spot = (address) => {
    const a = agents().find((x) => x.address === address);
    if (a) return `${a.space_name} / ${a.tab_name}`;
    const p = panes().find((x) => x.terminal === address);
    if (!p) return null;
    for (const s of spaces()) for (const tab of s.tabs) if (tab.id === p.tab) return `${s.name} / ${tab.name}`;
    return null;
  };
  return spot(t.address) ?? (t.parent ? spot(t.parent) : null) ?? "";
}

// "Space / name" as session-ref prints it: the name the terminal was given,
// else its tab's, else its program's.
export function title(t) {
  const [space, tab] = (where(t) || "").split(" / ");
  const name = t.name || tab || t.agent || "terminal";
  return space ? `${space} / ${name}` : name;
}

// Shows the terminal: its space and tab, focused. Agents and their helpers go
// through agent.focus; other terminals with a pane through pane.focus; a
// terminal with neither is peeked at.
export function show(t) {
  const a = t.address;
  if (agents().some((x) => x.address === a)) run("agent.focus", { terminal: a });
  else if (panes().some((p) => p.terminal === a)) run("pane.focus", { terminal: a });
  else run("terminal.peek", { terminal: a });
}

export async function goTo(ref) {
  const r = await resolve(ref);
  if (r.terminal) {
    show(r.terminal);
    return { ok: true, address: r.terminal.address };
  }
  notify({ title: "Session not found", body: r.problem, level: "warning", timeout: 8000 });
  return { ok: false, problem: r.problem };
}
