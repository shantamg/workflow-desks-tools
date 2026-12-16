// "Session: History…": the terminals you looked at, newest first, one row
// each as `Space / name (machine/id)` and how long ago. ↑/↓ and Enter (or a
// click) show one; Esc leaves. Opens on the row Back would go to.
import { div } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { terminals, theme, props, closeOverlay } from "herdr";
import { ago } from "./history.js";
import { live } from "./tracker.js";
import { label, title } from "./resolve.js";

export class HistoryList {
  constructor(_props, cx) {
    this.at = null;
    this.now = Date.now();
    this.handle = cx.focus_handle();
    this.handle.focus();
    cx.timer.after(80, () => this.handle.focus());
    cx.timer.every(30000, (cx) => {
      this.now = Date.now();
      cx.notify();
    });
  }

  close() {
    closeOverlay(props()?.overlay);
  }

  choose(row) {
    this.close();
    if (row) live.tracker?.pick(row.index, row.address);
  }

  render() {
    const t = theme();
    const tracker = live.tracker;
    const list = tracker ? tracker.rows() : [];
    if (this.at === null) this.at = Math.max(0, list.findIndex((r) => r.where === "back"));
    this.at = Math.min(this.at, Math.max(0, list.length - 1));
    const byAddress = new Map(terminals().map((x) => [x.address, x]));
    const row = (r, i) => {
      const term = byAddress.get(r.address) ?? { address: r.address };
      const dim = r.where === "forward";
      return h_flex().id(`sh-${i}`).px(10).h(30).gap(10).items_center().rounded(7).cursor_pointer()
        .when(i === this.at, (el) => el.bg(t.hover))
        .hover((s) => s.bg(t.hover))
        .on_click(() => this.choose(r))
        .child(div().w(8).flex_none().text_color(t.accent).child(r.where === "now" ? "●" : ""))
        .child(div().flex_1().truncate().text_color(dim ? t.muted : t.foreground)
          .child(`${title(term)} (${label(r.address)})`))
        .child(div().flex_none().text_size(11.5).text_color(t.dim)
          .child(r.where === "now" ? "now" : `${dim ? "forward · " : ""}${ago(r.at, this.now)}`));
    };
    const empty = tracker
      ? "Nothing yet: terminals you look at in Flow are listed here."
      : "History is kept by the flow layout; switch to it to record and go back.";
    return v_flex().id("session-history-list").track_focus(this.handle).w_full().min_h(0).p(16).gap(10).bg(t.popover).text_size(13)
      .on_key_down((e, cx) => {
        if (e.key === "escape") this.close();
        else if (e.key === "enter") this.choose(list[this.at]);
        else if (e.key === "down") this.at = Math.min(this.at + 1, list.length - 1);
        else if (e.key === "up") this.at = Math.max(this.at - 1, 0);
        else return;
        cx.stop_propagation();
        cx.notify();
      })
      .child(h_flex().items_center()
        .child(div().flex_1().text_size(15).font_semibold().text_color(t.foreground).child("Session history"))
        .child(div().text_size(11).text_color(t.dim).child("↑↓ Enter · Esc")))
      .child(list.length
        ? v_flex().id("sh-rows").flex_1().min_h(0).overflow_y_scrollbar().gap(1).children(list.map(row))
        : div().px(10).py(6).text_size(12).text_color(t.dim).child(empty));
  }
}
