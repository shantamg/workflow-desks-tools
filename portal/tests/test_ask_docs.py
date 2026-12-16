# Review source
'test ask docs'
import hashlib
from html.parser import HTMLParser
import os
import sys
import threading
import re
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import portal  # noqa: E402
from test_portal import NOW, Fixture, HttpTests, ask, owner  # noqa: E402

DOC = b"# Plan\n\nRead *this* first.\n\n![shot](a.png)\n"
PNG = portal.icon_png(4)


def served(data, ext):
    return f"{hashlib.sha256(data).hexdigest()[:24]}-1.{ext}"


class Tags(HTMLParser):
    def __init__(self):
        super().__init__()
        self.names, self.attrs = set(), set()

    def handle_starttag(self, tag, attrs):
        self.names.add(tag)
        self.attrs.update(k for k, _ in attrs)


def tags(html):

    t = Tags()
    t.feed(html)
    t.close()
    return t.names, t.attrs


class CopyTextTests(unittest.TestCase):
    def test_title_full_text_and_each_option(self):
        a = ask("k", NOW, "Ship it?\nThe build is green.\n\n- one\n- two", options=("A: yes", "B: <no>"),
                recommend="A")
        self.assertEqual(portal.copy_text(a),
                         "Ship it?\n\nThe build is green.\n\n- one\n- two\n\nA: yes (recommended)\nB: <no>")

    def test_without_body_or_options(self):
        self.assertEqual(portal.copy_text(ask("k", NOW, "Just this?", options=())), "Just this?")
        self.assertEqual(portal.copy_text(ask("k", NOW, "FYI: done", options=("OK", "Object"))), "FYI: done\n\nOK\nObject")

    def test_the_button_is_small_and_carries_the_text_escaped(self):
        a = ask("k", NOW, 'Pick "<b>"?', options=("A: x & y",))
        b = portal.copy_button(a)
        self.assertIn('class="copy"', b)
        self.assertIn('aria-label="Copy question"', b)
        self.assertIn('data-copy="Pick &quot;&lt;b&gt;&quot;?\n\nA: x &amp; y"', b)
        self.assertIn(b, portal.render_item_body(a, NOW, "t"))


class MarkdownTests(unittest.TestCase):
    IMG = {"a.png": "0" * 24 + "-1.png"}

    def md(self, text):
        return portal.render_markdown(text, self.IMG)

    def test_headings_lists_emphasis_code_tables_links_images(self):
        out = self.md("# T\n\n## U\n\n- a **b** _c_\n  - d\n1. e\n2. f\n\n`x<y`\n\n```\nif a < b:\n```\n\n"
                      "| A | B |\n|---|--:|\n| 1 | 2 |\n\n[site](https://example.com/?q=1&r=2) ![s](a.png)")
        for part in ("<h1>T</h1>", "<h2>U</h2>", "<ul><li>a <strong>b</strong> <em>c</em><ul><li>d</li></ul></li></ul>",
                     "<ol><li>e</li><li>f</li></ol>", "<code>x&lt;y</code>", "<pre><code>if a &lt; b:</code></pre>",
                     '<th>A</th><th class="al-r">B</th>', '<td class="al-r">2</td>',
                     '<a href="https://example.com/?q=1&amp;r=2" rel="noopener noreferrer" target="_blank">site</a>',
                     f'<img src="/attachments/{"0" * 24}-1.png" alt="s" loading="lazy">'):
            self.assertIn(part, out)

    def test_html_and_script_are_text(self):
        out = self.md('<script>alert(1)</script>\n\n<img src=x onerror="alert(1)">\n\n'
                      '<a href="javascript:alert(1)" onclick=x>t</a>\n\n# <iframe src=//e.com>\n\n'
                      '| <b onmouseover=1> |\n|---|\n| <svg onload=1> |\n\n- <style>*{}</style>')
        names, attrs = tags(out)
        self.assertTrue(names <= {"p", "h1", "div", "table", "thead", "tbody", "tr", "th", "td", "ul", "li"}, names)
        self.assertEqual(attrs, {"class"})
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", out)
        self.assertNotIn("<script", out)

    def test_only_https_links_and_attached_images(self):
        out = self.md("[a](javascript:alert(1)) [b](JAVASCRIPT:x) [c](data:text/html,x) [d](http://e.com) "
                      "[e](//e.com) [f](https://) [g](https://e_test.com/doc) <javascript:alert(1)> "
                      "![h](https://e.com/x.png) ![i](../secret.png) ![j](data:image/png;base64,AA) "
                      "![k](/attachments/" + "0" * 24 + "-1.png)")
        self.assertNotIn("<a ", out)
        self.assertNotIn("<img", out)
        self.assertNotIn("href", out)
        names, attrs = tags(out)
        self.assertEqual(names, {"p", "span"})
        self.assertEqual(attrs, {"class"})
        self.assertIn('<span class="mdmiss">[image: i]</span>', out)

    def test_on_attributes_never_reach_a_tag(self):
        for text in ('[x](https://e.com" onmouseover="a)', '![x" onerror="a](a.png)',
                     '<https://e.com/" onfocus="a>', 'https://e.com/"onload="a', "**<b onclick=a>**"):
            out = self.md(text)
            self.assertFalse({a for a in tags(out)[1] if a.startswith("on")}, (text, out))

    def test_deep_nesting_and_a_big_document_stay_cheap(self):
        self.assertIn("<blockquote>", self.md(">" * 5000 + " x"))
        self.assertIn("<li>", self.md("\n".join("  " * i + "- x" for i in range(300))))
        import time
        start = time.monotonic()
        self.md(("*a _b `c [d](e " * 20000)[:portal.MAX_DOC])
        self.assertLess(time.monotonic() - start, 5)


class DocViewTests(unittest.TestCase):
    def test_markup(self):
        v = portal.doc_view('plan <1>.md', "<p>x</p>", "/#a1")
        self.assertTrue(v.startswith('<div class="docview" id="docview" role="dialog" aria-modal="true" '
                                     'aria-labelledby="docview-h">'))
        self.assertIn('<h2 id="docview-h">plan &lt;1&gt;.md</h2>', v)
        self.assertIn('<a class="dclose" href="/#a1" data-back="any" aria-label="Close plan &lt;1&gt;.md">Close</a>', v)
        self.assertIn('<div class="md" tabindex="0"><article class="mdin"><p>x</p></article></div>', v)
        self.assertIn(v, portal.doc_page(v))

    def test_safe_area_and_scrolling_in_the_style(self):
        style = portal.STYLE
        self.assertIn(".docview{position:fixed;inset:0;", style)
        self.assertIn("env(safe-area-inset-top)", style.split(".docview .dbar{")[1].split("}")[0])
        md = style.split(".docview .md{")[1].split("}")[0]
        self.assertIn("overflow:auto", md)
        self.assertIn("env(safe-area-inset-bottom)", md)

    def test_chip_only_for_a_well_formed_md_file(self):
        a = ask("k", NOW, "Read?")
        a["files"] = [{"name": "plan.md", "file": "a" * 24 + "-1.md", "type": "md"},
                      {"name": "x.md", "file": "../../etc/passwd", "type": "md"},
                      {"name": "y.md", "file": "a" * 24 + "-1.png", "type": "md"},
                      {"name": "shot.png", "file": "b" * 24 + "-1.png", "type": "png"}, "junk"]
        self.assertEqual(portal.render_docs(a), f'<ul class="docs"><li><a class="doc" href="/doc/{"a" * 24}-1.md">'
                                                f'{portal.DOC_ICON}<span>plan.md</span></a></li></ul>')
        self.assertIn(portal.render_docs(a), portal.render_item_body(a, NOW, "t"))
        self.assertEqual(portal.render_docs(ask("k", NOW, "Read?")), "")


class DocHttpTests(Fixture):
    req = HttpTests.req

    def setUp(self):
        Fixture.setUp(self)
        self.sock = os.path.join(self.tmp.name, "p.sock")
        self.server = portal.make_server(self.cfg, socket_path=self.sock)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.att = self.hq / "INBOX" / "attachments"
        self.att.mkdir()
        (self.att / served(DOC, "md")).write_bytes(DOC)
        (self.att / served(PNG, "png")).write_bytes(PNG)
        a = ask("plan", NOW, "Read the plan?")
        a["images"] = [served(PNG, "png")]
        a["files"] = [{"name": "plan.md", "file": served(DOC, "md"), "type": "md"},
                      {"name": "a.png", "file": served(PNG, "png"), "type": "png"}]
        self.ask = a
        self.write_data("asks", [a])

    def tearDown(self):
        portal.Handler.portal.watcher.stop()
        self.server.shutdown()
        self.server.server_close()
        Fixture.tearDown(self)

    def test_the_page_shows_the_chip_and_the_copy_button(self):
        page = self.req("GET", "/", owner())[2].decode()
        self.assertIn(f'id="{portal.anchor(self.ask["id"])}"', page)
        item = self.req("GET", f"/item/{portal.item_id(self.ask['id'])}?frag=1",
                        owner(**{"Sec-Fetch-Site": "same-origin"}))[2].decode()
        self.assertIn(f'<a class="doc" href="/doc/{served(DOC, "md")}">', item)
        self.assertIn('class="copy" data-copy="Read the plan?', item)

    def test_the_view_renders_with_the_asks_images(self):
        status, headers, data = self.req("GET", f"/doc/{served(DOC, 'md')}", owner())
        self.assertEqual(status, 200)
        self.assertTrue(headers["Content-Type"].startswith("text/html"))
        self.assertIn("script-src 'self'", headers["Content-Security-Policy"])
        full = data.decode()
        self.assertTrue(full.startswith("<!doctype html>"))
        v = full[full.index('<div class="docview" id="docview"'):]
        self.assertIn('<h2 id="docview-h">plan.md</h2>', v)

        self.assertIn(f'href="/item/{portal.item_id(self.ask["id"])}" data-back="any"', v)
        self.assertIn("<h1>Plan</h1><p>Read <em>this</em> first.</p>", v)
        self.assertIn(f'<img src="/attachments/{served(PNG, "png")}" alt="shot"', v)
        self.assertEqual(re.findall(r"<script[^>]*>", full), [f'<script src="/sheet.js?v={portal.Handler.portal.build}">']
                         if portal.Handler.portal.build else ['<script src="/sheet.js">'])

    def test_traversal_and_unlisted_names_are_refused(self):
        name = served(DOC, "md")
        secret = self.hq / "secret.md"
        secret.write_text("# secret")
        other = "c" * 24 + "-1.md"
        (self.att / other).write_text("# not listed")
        link = "d" * 24 + "-1.md"
        os.symlink(secret, self.att / link)
        a = dict(self.ask, files=self.ask["files"] + [{"name": "l.md", "file": link, "type": "md"},
                                                      {"name": "s.md", "file": "../secret.md", "type": "md"}])
        self.write_data("asks", [a])
        for path in ["/doc/../secret.md", "/doc/%2e%2e/secret.md", "/doc/..%2fsecret.md", "/doc/../../portal.py",
                     f"/doc/{name}/", f"/doc//{name}", f"/doc/./{name}", f"/doc/{name}%00", f"/doc/{name[:-3]}.MD",
                     f"/doc/{name[:-5]}-2.md", f"/doc/{other}", f"/doc/{link}", "/doc/", "/doc",
                     f"/doc/{served(PNG, 'png')}"]:
            self.assertEqual(self.req("GET", path, owner())[0], 404, path)
        self.assertEqual(self.req("GET", f"/doc/{name}", owner())[0], 200)

        self.write_data("asks", [])
        self.assertEqual(self.req("GET", f"/doc/{name}", owner())[0], 404)
        self.write_data("asks", [a])
        self.assertEqual(self.req("GET", f"/doc/{name}", {"X-Forwarded-For": "1.2.3.4"})[0], 403)


if __name__ == "__main__":
    unittest.main()
