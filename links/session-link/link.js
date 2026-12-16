// Cmd-click on herdr://machine/id or https://herdr.invalid/machine/id:
// show that terminal, or say in a toast why it can't be shown.
import { isRefLink, parseRef, goTo } from "./resolve.js";

export async function handleLink(click) {
  const text = click.link.kind === "url" ? click.link.url : click.link.raw;
  if (!isRefLink(text)) return "pass";
  const ref = parseRef(text);
  if (!ref) return "pass";
  await goTo(ref);
  return "handled";
}
