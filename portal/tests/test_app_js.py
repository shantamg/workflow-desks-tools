# Review source
'test app js'
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import portal  # noqa: E402

NODE = shutil.which("node")


@unittest.skipUnless(NODE, "node is not installed")
class AppScriptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.app = Path(cls.tmp.name) / "app.js"
        cls.app.write_text(portal.SCRIPT % (portal.MAX_IMAGE, portal.MAX_IMAGES, portal.MAX_UPLOAD, portal.MEETING_MAX,
                                           portal.CHAT_CLIENT_MS))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_scenario(self, name):
        p = subprocess.run([NODE, str(HERE / "app_harness.js"), str(self.app), name],
                           capture_output=True, text=True, timeout=30)
        out = json.loads(p.stdout or "{}")
        self.assertNotIn("error", out, out.get("error"))
        return out

    def test_queue_stream_does_not_clobber_a_draft_typed_during_fetch(self):
        out = self.run_scenario("liveQueueDraft")
        self.assertEqual(out["currentVersionFetched"], 0)
        self.assertTrue(out["held"])
        self.assertFalse(out["applied"])
        self.assertEqual(out["reloads"], 0)

    def test_his_answer_from_flows_dialog_redraws_flow_at_once(self):
        out = self.run_scenario("flowOwnAnswer")
        self.assertEqual(out["flow"], {"receipt": True, "applied": 1, "queueRefresh": 0})

    def test_a_live_update_waits_for_a_tap_on_the_icon_and_keeps_his_reply_and_open_sections(self):
        out = self.run_scenario("liveWaitsForTap")
        self.assertEqual(out["afterEvent"], {"swapped": False, "icon": True, "label": "Updated"})
        self.assertFalse(out["afterWait"])
        self.assertEqual(out["tapWhileTyped"], {"swapped": False, "text": "my half-written reply", "inPage": True})
        self.assertTrue(out["tapApplied"])
        self.assertEqual(out["open"], {"g2": True, "ask-aQ": True, "more-aQ": True, "answered": False})
        self.assertEqual(out["reloads"], 0)

    def test_a_reload_keeps_what_he_had_open(self):
        out = self.run_scenario("reloadKeepsOpen")
        self.assertTrue(out["answeredOpen"])
        self.assertIsNone(out["left"])
        self.assertEqual(out["saved"], {"at": "/", "open": {"answered": True}})

    def test_build_stream_waits_until_the_reply_and_picture_are_cleared(self):
        out = self.run_scenario("buildWaitsForDraft")
        self.assertEqual(out["whileTyping"], [0, "unsent reply", 1])
        self.assertEqual(out["whilePicked"], 0)
        self.assertEqual(out["reloads"], 1)

    def test_ack_and_lower_post_with_fetch_and_redraw_the_open_ask(self):
        out = self.run_scenario("markFetch")
        self.assertEqual(out["posts"], [
            ["/lower", "example:/desk:test-ask", "application/json"],
            ["/ack", "example:/desk:test-ask", "application/json"],
        ])
        self.assertEqual(out["/lower"], {"open": True, "actions": ["/answer"]})
        self.assertEqual(out["/ack"], {"open": True, "actions": ["/undo"]})
        self.assertEqual(out["reloads"], 0)

    def test_review_tap_on_standalone_page_fetches_the_next_item_in_place(self):
        out = self.run_scenario("standaloneReviewTap")
        self.assertEqual(out["calls"], [["POST", "/answer"], ["GET", "/item/0123456789abcdef?frag=1"]])
        self.assertEqual((out["sentItem"], out["nextItem"]), ("D1", "A2"))
        self.assertTrue(out["cleared"])
        self.assertEqual(out["reloads"], 0)

    def test_queue_dialog_converges_on_cross_tab_ack_and_stale_submit(self):
        out = self.run_scenario("queueCrossTab")
        receipt = {"receipt": True, "form": False, "draft": "unsent", "picked": True}
        self.assertEqual(out["sse"], receipt)
        self.assertFalse(out["appliedOnClose"])
        self.assertTrue(out["iconOnClose"])
        self.assertTrue(out["disabledUntilRefill"])
        self.assertEqual(out["stale"], receipt)
        self.assertEqual(out["reloads"], 0)

    def test_queue_redraws_answered_out_of_order_keep_the_newest(self):
        self.assertEqual(self.run_scenario("refreshOutOfOrder")["main"], "<p>newer</p>")

    def test_a_replaced_forced_redraw_timing_out_never_reloads_the_newer_page(self):
        out = self.run_scenario("refreshTimeoutAfterNewer")
        self.assertEqual((out["main"], out["reloads"]), ("<p>newer</p>", 0))

    def test_a_picked_file_in_add_note_outside_main_holds_a_new_build_reload(self):
        out = self.run_scenario("noteOutsideMainBusy")
        self.assertEqual((out["picked"], out["empty"]), (True, False))

    def test_the_desk_picker_is_busy_only_when_he_changed_it(self):
        out = self.run_scenario("pickerBusy")
        self.assertEqual((out["untouched"], out["picked"], out["draftDesk"], out["backToHq"]),
                         (False, True, False, True))

    def test_a_hash_to_an_ask_opens_it(self):
        out = self.run_scenario("hashOpensAsk")
        self.assertFalse(out["openedByOther"])
        self.assertTrue(out["groupOpen"])
        self.assertTrue(out["scrolled"])

    def test_copy_button_copies_and_says_copied_for_a_moment(self):
        out = self.run_scenario("copy")
        self.assertEqual(out["written"], "Pick one?\n\nA: yes\nB: no")
        self.assertTrue(out["prevented"])
        self.assertEqual(out["copied"], {"label": "Copied", "done": True})
        self.assertEqual(out["held"], "Copied")
        self.assertEqual(out["after"], {"label": "", "done": False})

        self.assertEqual((out["exec"], out["selected"]), ("copy", "Pick one?\n\nA: yes\nB: no"))
        self.assertEqual(out["fallback"], {"label": "Copied", "left": False})
        self.assertEqual(out["failed"], "Not copied")

    def test_a_markdown_chip_is_a_plain_link_to_its_page(self):
        out = self.run_scenario("doc")
        self.assertFalse(out["prevented"], "the document opens as a page of its own (round 9)")
        self.assertEqual((out["navigations"], out["reloads"]), ([], 0))
        self.assertNotIn("frag=1", portal.SCRIPT.split("// ---- documents")[1].split("// ---- copy")[0])

    def test_thumbnail_tap_opens_in_page_viewer_without_navigating(self):
        out = self.run_scenario("thumbnail")
        self.assertTrue(out["prevented"], "the link's navigation must be cancelled")
        self.assertEqual(out["viewerSrc"], "/attachments/abc-1.png")
        self.assertFalse(out["viewerInMain"], "outside <main>, so a live swap cannot remove it")
        self.assertEqual((out["navigations"], out["opened"], out["reloads"]), ([], [], 0))
        self.assertTrue(out["closedByTap"])
        self.assertTrue(out["closedByEscape"])
        self.assertTrue(out["closedBySwipe"])

    def test_open_images_shows_a_list_at_an_index_and_moves_through_it(self):
        out = self.run_scenario("gallery")
        g = "/attachments/g-%d.png"
        self.assertEqual(out["steps"], [[g % 2, "2 / 3"], [g % 3, "3 / 3"], [g % 1, "1 / 3"], [g % 3, "3 / 3"]])
        self.assertTrue(out["openAfterMoves"])
        self.assertEqual(out["single"], ["/x/one.jpg", 1, ["Close"]], "one image: clamped index, no counter, no arrows")

    def test_arrow_buttons_move_and_x_closes(self):
        out = self.run_scenario("buttons")
        self.assertEqual(out["labels"], ["Previous image", "Next image", "Close"])
        self.assertEqual(out["steps"], ["/a/1.png", "/a/2.png", "/a/3.png"])
        self.assertTrue(out["openAfterArrows"], "a tap on an arrow is not a tap that closes")
        self.assertTrue(out["closedByX"])

    def test_refresh_button_reloads_when_its_fetch_fails(self):
        out = self.run_scenario("refreshFails")
        self.assertEqual(out["fetches"], 1)
        self.assertEqual(out["reloads"], 1)

    def test_refresh_button_reloads_when_its_fetch_hangs(self):
        out = self.run_scenario("refreshHangs")
        self.assertEqual(out["reloadsBeforeTimeout"], 0)
        self.assertEqual(out["reloads"], 1)

    def test_refresh_button_swaps_page_and_goes_away(self):
        out = self.run_scenario("refreshWorks")
        self.assertEqual(out["mainHtml"], "<p>new</p>")
        self.assertIsNone(out["button"])
        self.assertEqual(out["reloads"], 0)

    def test_refresh_button_keeps_work_when_page_is_new_code_while_typing(self):
        out = self.run_scenario("newBuildWhileTyping")
        self.assertEqual(out["fetches"], 1)
        self.assertEqual(out["reloads"], 0)

    def test_refresh_button_keeps_work_when_page_has_no_main_while_typing(self):
        out = self.run_scenario("noMainWhileTyping")
        self.assertEqual(out["fetches"], 1)
        self.assertEqual(out["reloads"], 0)

    def test_new_build_while_idle_reloads_once_the_page_fetches(self):
        out = self.run_scenario("newBuildIdle")
        self.assertEqual((out["reloads"], out["fetches0"], out["button"]), (1, 1, None))

    def test_a_reply_typed_in_a_question_blocks_the_new_version_reload(self):
        out = self.run_scenario("replyDraftSurvivesReload")
        self.assertEqual(out["tapped"], {"reloads": 0, "confirms": []})
        self.assertEqual(out["restored"], {"value": "my reply draft", "open": [True, True, True], "busy": True})
        self.assertEqual(out["afterSend"], "{}")

        self.assertEqual(json.loads(out["afterGone"])["r-aQ"]["v"], "again")

    def test_a_picked_picture_blocks_reload_until_it_is_cleared(self):
        out = self.run_scenario("pictureBlocksReload")
        self.assertEqual(out["blocked"], {"reloads": 0, "spinning": False, "files": 1})
        self.assertEqual(out["reloads"], 1)

    def test_back_online_no_connection_clears_to_new_version(self):
        out = self.run_scenario("onlineClearsNoConnection")
        self.assertEqual(out["offline"], "No connection")
        self.assertEqual(out["build"], {"label": "New version", "off": False, "reloads": 0,
                                        "text": "New version of the portal, tap to reload"})

    def test_back_online_no_connection_clears_to_updated(self):
        out = self.run_scenario("onlineClearsRefreshOffline")
        self.assertEqual((out["offline"], out["label"], out["off"]), ("No connection", "Updated", False))

    def test_auto_reload_waits_offline_and_reloads_back_online(self):
        out = self.run_scenario("autoReloadOffline")
        self.assertEqual(out["offline"], {"reloads": 0, "fetches": 0, "label": "No connection"})
        self.assertEqual((out["fetches"], out["reloads"]), (1, 1))

    def test_auto_reload_retries_with_backoff_while_the_server_is_down(self):
        out = self.run_scenario("autoReloadRetries")
        self.assertEqual(out["reloadsWhileDown"], 0)
        self.assertEqual(out["delays"], [1000, 2000])
        self.assertEqual((out["fetches"], out["reloads"]), (3, 1))

    def test_new_version_is_announced_once_in_a_polite_live_region(self):
        out = self.run_scenario("liveRegion")
        self.assertEqual(out["region"], {"text": "New version available", "role": "status", "live": "polite", "cls": "sr"})
        self.assertEqual(out["after"], "read")

    def test_new_build_while_busy_shows_new_version_then_reloads_once_idle(self):
        out = self.run_scenario("newBuildWhileBusy")
        self.assertEqual(out["whileBusy"], {"reloads": 0, "label": "New version", "build": True,
                                            "text": "New version of the portal, tap to reload"})
        self.assertEqual(out["afterData"], {"label": "New version", "text": "New version of the portal, tap to reload"})
        self.assertEqual(out["stillTyping"], 0)
        self.assertEqual(out["reloads"], 1)

    def test_new_version_tap_reloads_in_full_without_a_swap(self):
        out = self.run_scenario("newBuildTap")
        self.assertEqual((out["reloads"], out["fetches"]), (1, 0))

    def test_new_version_tap_offline_says_so_and_stays_tappable(self):
        out = self.run_scenario("newBuildTapOffline")
        self.assertEqual(out["reloads"], 0)
        self.assertEqual(out["label"], "No connection")
        self.assertFalse(out["button"]["disabled"])
        self.assertIn("connection", out["button"]["text"].lower())

    def test_data_change_while_busy_says_updated(self):
        out = self.run_scenario("dataWhileBusy")
        self.assertEqual((out["label"], out["build"]), ("Updated", False))
        self.assertEqual(out["button"]["text"], "New question: X \u00b7 tap to show")
        self.assertEqual(out["reloads"], 0)

    def test_refresh_button_offline_says_so_and_stays_tappable(self):
        out = self.run_scenario("refreshOffline")
        self.assertEqual(out["reloads"], 0)
        self.assertIsNotNone(out["button"])
        self.assertFalse(out["button"]["disabled"])
        self.assertIn("connection", out["button"]["text"].lower())

    def test_answered_question_becomes_a_strip_undo_ten_seconds_then_wait_no(self):
        out = self.run_scenario("stripTiming")
        self.assertTrue(out["inPlace"], "the strip takes the question's place")
        self.assertFalse(out["toasts"], "no banner")
        self.assertEqual(out["at0"], {"undo": True, "wait": False, "state": "Answered: B", "gone": False})
        self.assertEqual(out["at9999"], out["at0"], "Undo until the 10 s are up")
        self.assertEqual(out["fill"]["duration"], "10000ms", "the fill runs over the whole window")
        self.assertTrue(-100 <= out["fill"]["delay"] <= 0, out["fill"])
        self.assertEqual(out["at10000"], {"undo": False, "wait": True, "state": "Answered: B", "gone": False})
        self.assertTrue(out["opened"])
        self.assertTrue(out["closed"])

    def test_wait_no_stays_through_live_swaps_until_he_refreshes(self):
        out = self.run_scenario("stripUntilRefresh")
        self.assertEqual(out["afterSwap"], {"undo": False, "wait": True, "state": "Answered: B", "gone": False})
        self.assertTrue(out["pressed"], "pressed at the touch, before the click")
        self.assertTrue(out["busyAtOnce"], "the spinner shows at once")
        self.assertEqual(out["label"], "Refreshing\u2026")
        self.assertTrue(out["stripGone"])

    def test_saved_note_turns_the_button_into_sent_until_he_touches_the_form(self):
        out = self.run_scenario("noteSent")
        self.assertEqual(out["saved"], {"text": "Sent", "sent": True, "err": None,
                                        "status": "Saved to HQ inbox: Call <the> plumber (note)"})
        self.assertFalse(out["toasts"], "no banner at the top")
        self.assertTrue(out["afterOwnFocus"], "pressing the button itself does not undo Sent before the click")
        self.assertTrue(out["tapSentPrevented"], "a tap on Sent posts nothing")
        self.assertEqual(out["afterTapSent"], {"text": "Save to HQ", "sent": False, "status": "", "err": None})
        for k in ("focusin", "pointerdown", "input", "change"):
            self.assertEqual(out[k], "Save to HQ", k)
        self.assertTrue(out["outsideForm"], "only the note form turns it back")
        self.assertEqual(out["failed"]["err"], "The voice memo is over 300 MB. Split the recording, then use the Send to HQ Shortcut.")
        self.assertEqual(out["failed"]["text"], "Save to HQ")
        self.assertFalse(out["errorToasts"], "the error is above the button, not at the top")
        self.assertEqual(out["errorAfterFocus"], out["failed"]["err"], "it stays while he only looks")
        self.assertIsNone(out["errorAfterInput"], "and goes once he edits")

    def test_a_pick_over_the_limits_is_refused_in_the_dialog_then_above_save(self):

        out = self.run_scenario("pickRefused")
        self.assertEqual(out["tooMany"], {"dialog": "At most 8 images.", "aboveSave": None})
        self.assertEqual(out["thenFine"], {"dialog": None, "aboveSave": None})
        self.assertEqual(out["closed"], {"dialog": None, "aboveSave": "At most 8 images."})
        message = "The voice memo is over 300 MB. Split the recording, then use the Send to HQ Shortcut."
        self.assertTrue(out["voiceFits"])
        self.assertEqual(out["voiceTooBig"], {"dialog": message, "aboveSave": None, "cleared": True})
        self.assertEqual(out["voiceSubmit"], {"prevented": True, "requests": 0, "message": message})

    def test_undo_from_the_strip_puts_the_question_back_in_place(self):
        self.assertTrue(self.run_scenario("stripUndo")["back"])

    def test_a_row_that_changes_height_keeps_its_top_in_view_below_the_band(self):
        out = self.run_scenario("stripScroll")
        smooth = "smooth"

        self.assertEqual(out["above"], [{"top": 1000 - 300 - 71, "behavior": smooth}], "a strip above the viewport")
        self.assertEqual(out["underBand"], [{"top": 1000 + 30 - 71, "behavior": smooth}], "a question under the band")
        self.assertEqual(out["visible"], [], "a strip already in view does not move")

    def test_a_receipt_drawn_above_the_item_dialogs_body_scrolls_into_view(self):
        out = self.run_scenario("receiptScroll")

        self.assertEqual(out["above"], {"receipt": True, "body": [{"top": 466 - 80 - 12, "behavior": "smooth"}], "page": []})
        self.assertEqual(out["visible"], {"receipt": True, "body": [], "page": []}, "a receipt already in view does not move")
        self.assertEqual(out["moved"], {"receipt": True, "body": [], "page": []}, "he touched the page while it was fetched")

    def test_a_receipt_drawn_under_the_band_on_the_items_own_page_scrolls_into_view(self):
        out = self.run_scenario("receiptPage")

        self.assertEqual(out["above"], {"receipt": True, "page": [{"top": 1000 + 48 - 71, "behavior": "smooth"}]})
        self.assertEqual(out["visible"], {"receipt": True, "page": []}, "a receipt already in view does not move")

    def test_a_live_swap_scrolls_only_to_an_open_strip_it_pushed_from_view(self):
        out = self.run_scenario("stripSwapScroll")
        self.assertEqual(out["pushedUp"], {"open": True, "there": True,
                                           "scrolls": [{"top": 1000 - 300 - 71, "behavior": "smooth"}]})
        for name in ["scrolledAbove", "scrolledBelow", "pushedBelow", "stays"]:
            self.assertEqual(out[name], {"open": True, "there": True, "scrolls": []}, name)

    def test_a_touch_wheel_or_key_during_the_collapse_cancels_the_scroll(self):
        out = self.run_scenario("stripScrollCancelled")
        for kind in ["touchstart", "wheel", "keydown"]:
            self.assertEqual(out[kind], [], kind)

    def test_a_touch_wheel_or_key_stops_our_running_smooth_scroll_once(self):
        out = self.run_scenario("stripScrollStopped")
        for kind, top in [("touchstart", 1000), ("wheel", 1120), ("wheelLines", 1120), ("keydown", 1000),
                          ("touchmove", 1000), ("pointerdown", 1000)]:
            self.assertEqual(out[kind], {"ours": 1, "stop": [{"top": top, "behavior": "auto"}], "again": []}, kind)
        self.assertEqual(out["none"], [], "his own scroll, with none of ours running, is left alone")

    def test_a_live_swap_while_he_scrolls_leaves_the_open_strip_alone(self):
        out = self.run_scenario("stripSwapWhileScrolling")
        for name in ["fingerDown", "swipeDown", "fling", "wheel"]:
            self.assertEqual(out[name], 0, name)
        for name in ["tap", "flingOver", "shortened"]:
            self.assertEqual(out[name], 1, name)

    def test_a_finger_lifted_on_a_node_a_swap_detached_no_longer_holds_the_strip(self):
        out = self.run_scenario("stripSwapAfterDetachedLift")
        self.assertTrue(out["detached"])
        self.assertEqual(out["fingerDown"], 0, "a finger down: the swap leaves the strip alone")
        self.assertEqual(out["idleAfter"], 1, "lifted on the detached node: the next swap keeps the strip")
        self.assertEqual(out["restingNow"], 0, "1 s after its last move a finger still counts as down")
        self.assertEqual(out["still29"], 0, "a still hold, the change landing 2.9 s into the press: no scroll")
        self.assertEqual(out["still49"], 0, "nor 4.9 s into it")
        self.assertEqual(out["expired"], 1, "10.6 s with no touch event at all: taken as lifted")

    def test_only_authoritative_signals_lift_a_finger_whose_touchend_was_lost(self):
        out = self.run_scenario("stripLiftSignals")
        for name in ["pointerup", "pagehide", "hidden"]:
            self.assertEqual(out[name], 1, name)
        for name in ["pointercancel", "mouseup"]:
            self.assertEqual(out[name], 0, name)

    def test_a_live_swap_after_he_moved_leaves_the_open_strip_alone(self):
        out = self.run_scenario("stripSwapDuringSwipe")
        for kind in ["touchstart", "wheel", "keydown"]:
            self.assertEqual(out[kind], {"open": True, "scrolls": []}, kind)

    def test_wait_no_shows_restoring_then_restored_and_goes_when_the_ask_is_back(self):
        out = self.run_scenario("stripWaitNo")
        self.assertEqual(out["sent"], {"undo": False, "wait": False, "state": "Wait, no sent \u00b7 restoring", "gone": True})
        self.assertEqual(out["restored"]["state"], "Restored")
        self.assertFalse(out["askBack"], "the restored ask itself shows; its strip goes")

    def test_banner_names_the_change_and_stays_quiet_for_what_he_cannot_see(self):
        c = self.run_scenario("whatChanged")["cases"]
        self.assertEqual(c["nothing"], "")
        self.assertEqual(c["hiddenChange"], "", "a row in a closed group")
        self.assertEqual(c["seenChange"], "Your answer, delivered: Pick \u00b7 tap to show")
        self.assertEqual(c["noteSent"], "Your note, sent to Tooling: Fix it \u00b7 tap to show")
        self.assertEqual(c["newClosedGroup"], "", "a new question in a closed group")
        self.assertEqual(c["newOpenGroup"], "New question: Rename it? \u00b7 tap to show")
        self.assertEqual(c["newUrgent"], "New question: Site down \u00b7 tap to show")
        self.assertEqual(c["newNote"], "", "his own new note is no news")
        self.assertEqual(c["newReply"], "New reply: Done in #42. \u00b7 tap to show", "Answers sit at the top: always seen")
        self.assertEqual(c["goneReading"], "Closed elsewhere: Pick one \u00b7 tap to show")
        self.assertEqual(c["goneNotReading"], "")
        self.assertEqual(c["two"], "A (and 1 more) \u00b7 tap to show")


class ThumbnailMarkupTests(unittest.TestCase):
    def test_thumbnail_link_does_not_open_a_new_window(self):
        html = portal.render_thumbs(["0123456789abcdef01234567-1.png"])
        self.assertIn('href="/attachments/0123456789abcdef01234567-1.png"', html)
        self.assertNotIn("_blank", html)


class LiveMarkupTests(unittest.TestCase):


    def test_rows_carry_kind_state_and_line(self):
        ask = {"id": "model-node:/d/s:k", "key": "k", "question": "Rename <it>?\nbody", "options": ["A: yes"],
               "priority": 1, "reason": "down: x", "desk": {"label": "Product / s"}, "asked_at": "2026-11-29T00:00:00Z"}
        html = portal.render_queue_row(ask, 1_796_000_000)
        self.assertIn(' data-kind="ask" data-sig="', html)
        self.assertIn(' data-say="Rename &lt;it&gt;?" data-urgent>', html)
        note = {"nonce": "a" * 24, "kind": "note", "created": "2026-11-29T00:00:00Z", "title": "Fix <it>",
                "state": "new", "routed_to": None}
        sig = lambda h: h.split('data-sig="')[1].split('"')[0]
        new = portal.render_note(note, 1_796_000_000)
        self.assertIn(f'<li class="row note" id="n-{"a" * 24}" data-kind="note"', new)
        self.assertIn('data-say="Your note, new: Fix &lt;it&gt;"', new)
        sent = portal.render_note(dict(note, state="sent", routed_to="Tooling / t (hub-node/t1)"), 1_796_000_000)
        self.assertIn('data-say="Your note, sent to Tooling / t (hub-node/t1): Fix &lt;it&gt;"', sent)
        self.assertNotEqual(sig(new), sig(sent))
        self.assertEqual(sig(new), sig(portal.render_note(note, 1_796_000_999)), "age is not state")


if __name__ == "__main__":
    unittest.main()
