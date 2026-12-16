// The session-link mod's views, by props().part:
// - "tracker": a 1 px block in the flow layout that records what you look at
//   and takes session-link.back / .forward / .history (tracker.js);
// - "history": the Session history dialog (history-list.js);
// - none: the "Go to session…" picker (go.js).
import { View } from "gpui-kit";
import { props } from "herdr";
import { GoToSession } from "./go.js";
import { Tracker } from "./tracker.js";
import { HistoryList } from "./history-list.js";

const PARTS = { tracker: Tracker, history: HistoryList };

export default class SessionLink extends View {
  init(_props, cx) {
    const mine = props() ?? {};
    const Part = PARTS[mine.part] ?? GoToSession;
    this.part = new Part(mine, cx);
  }

  render(cx) {
    return this.part.render(cx);
  }

  close(cx) {
    return this.part.close?.(cx);
  }
}
