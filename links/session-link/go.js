// "Go to session…": type an id (t5b, model-node/t6x), a pasted link, or part of a
// name or "Space / tab"; ↑/↓ and Enter show the terminal, Esc leaves.
import { div } from "gpui-kit";
import { v_flex, h_flex, InputState, Input } from "gpui-base";
import { terminals, theme, props, closeOverlay } from "herdr";
import { parseRef, goTo, show, label, where } from "./resolve.js";

const MAX = 12;

export class GoToSession {
  constructor(_props, cx) {
    this.filter = "";
    this.at = 0;
    this.input = InputState.new({ placeholder: "t5b, model-node/t6x, a link, or part of a name…" });
    this.input.on("change", (_e, cx) => { this.filter = this.input.value(); this.at = 0; cx.notify(); });
    this.input.on("submit", () => this.submit());
    this.input.focus();
    cx.timer.after(600, () => this.input.focus());
    this.handle = cx.focus_handle();
  }

  close() {
    closeOverlay(props()?.overlay);
  }

  matches() {
    const words = this.filter.trim().toLowerCase().replace(/^(?:herdr:\/\/|https?:\/\/herdr\.invalid\/)/, "").split(/\s+/).filter(Boolean);
    const live = terminals().filter((t) => t.state === "live" && typeof t.address === "string");
    const text = (t) => [label(t.address), t.name ?? "", where(t), t.agent ?? ""].join(" ").toLowerCase();
    const hits = live.filter((t) => words.every((w) => text(t).includes(w)));
    // With one word: exact ids first, then exact names, then the rest in core order.
    const one = words.length === 1 ? words[0] : null;
    const rank = (t) => (!one ? 0 : label(t.address).toLowerCase().endsWith("/" + one) ? 0 : t.name?.toLowerCase() === one ? 1 : 2);
    return hits.map((t, i) => [t, i]).sort((a, b) => rank(a[0]) - rank(b[0]) || a[1] - b[1]).map(([t]) => t).slice(0, MAX);
  }

  submit() {
    const pick = this.matches()[this.at];
    this.close();
    if (pick) return show(pick);
    const ref = parseRef(this.filter);
    if (ref) goTo(ref);
  }

  render() {
    const t = theme();
    const list = this.matches();
    this.at = Math.min(this.at, Math.max(0, list.length - 1));
    const row = (x, i) => h_flex().id(`sl-${i}`).px(10).h(30).gap(10).items_center().rounded(7).cursor_pointer()
      .when(i === this.at, (el) => el.bg(t.hover))
      .hover((s) => s.bg(t.hover))
      .on_click(() => { this.close(); show(x); })
      .child(div().w(130).flex_none().truncate().text_color(t.foreground).font_medium().child(label(x.address)))
      .child(div().flex_1().truncate().text_color(t.foreground).child(x.name ?? ""))
      .child(div().max_w(240).truncate().text_size(11.5).text_color(t.dim).child(where(x)));
    return v_flex().id("session-link").track_focus(this.handle).w_full().min_h(0).p(16).gap(10).bg(t.popover).text_size(13)
      .on_key_down((e, cx) => {
        if (e.key === "escape") this.close();
        else if (e.key === "down") this.at = Math.min(this.at + 1, list.length - 1);
        else if (e.key === "up") this.at = Math.max(this.at - 1, 0);
        else return;
        cx.stop_propagation();
        cx.notify();
      })
      .child(h_flex().items_center().child(div().flex_1().text_size(15).font_semibold().text_color(t.foreground).child("Go to session…"))
        .child(div().text_size(11).text_color(t.dim).child("Esc")))
      .child(h_flex().h(36).flex_none().px(10).items_center().rounded(9).border_1().border_color(t.accent).bg(t.background)
        .child(Input.new(this.input).flex_1().h_full().text_size(12.8).text_color(t.foreground)))
      .child(list.length
        ? v_flex().gap(1).children(list.map(row))
        : div().px(10).py(6).text_size(12).text_color(t.dim).child(this.filter ? "No live terminal matches; Enter reports why." : "No live terminals."));
  }
}
