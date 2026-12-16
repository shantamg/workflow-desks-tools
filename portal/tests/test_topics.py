# Review source
'test topics'
import json
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import topics  # noqa: E402


def ask(q, topic=None, key="k1"):
    a = {"id": f"m:/d:{key}", "key": key, "question": q}
    if topic is not None:
        a["topic_id"] = topic
    return a


class CatalogTests(unittest.TestCase):
    def test_default_catalog_has_the_four_pilot_topics(self):
        ids = [t["id"] for t in topics.load_catalog(None)]
        self.assertEqual(ids, ["email-pilot", "merge-path", "meeting-notes", "usage-accounts"])

    def test_hq_catalog_replaces_the_default(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "data").mkdir()
            (Path(d) / "data" / "topics.json").write_text(json.dumps(
                {"topics": [{"id": "garden", "label": "Garden", "aliases": ["tomatoes"]}]}))
            self.assertEqual([t["id"] for t in topics.load_catalog(Path(d))], ["garden"])

    def test_a_broken_hq_catalog_falls_back_to_the_default(self):
        for text in ["{", json.dumps({"topics": [{"id": "Bad Id", "label": "x"}]}), json.dumps({"topics": "x"}),
                     json.dumps({"topics": [{"id": "unsorted", "label": "Clash"}]})]:
            with tempfile.TemporaryDirectory() as d:
                (Path(d) / "data").mkdir()
                (Path(d) / "data" / "topics.json").write_text(text)
                self.assertEqual(topics.load_catalog(Path(d)), topics.DEFAULT_CATALOG, text)


class AssignTests(unittest.TestCase):
    cat = topics.DEFAULT_CATALOG

    def test_explicit_desk_topic_wins(self):
        a = topics.assign(ask("Should the merge path use rulesets?", topic="usage-accounts"), self.cat)
        self.assertEqual((a["id"], a["source"]), ("usage-accounts", "desk"))

    def test_unknown_explicit_topic_is_ignored_then_aliases_decide(self):
        a = topics.assign(ask("Merge path: keep the owner-only ruleset?", topic="no-such-topic"), self.cat)
        self.assertEqual((a["id"], a["source"]), ("merge-path", "alias"))

    def test_alias_match_is_whole_words_and_case_blind(self):
        self.assertEqual(topics.assign(ask("The EMAIL PILOT sends tomorrow"), self.cat)["id"], "email-pilot")
        self.assertEqual(topics.assign(ask("emailpilots are a thing"), self.cat)["id"], topics.UNSORTED)

    def test_two_topics_matching_is_unsorted_not_forced(self):
        a = topics.assign(ask("Email pilot account usage over the limit"), self.cat)
        self.assertEqual((a["id"], a["source"]), (topics.UNSORTED, "ambiguous"))

    def test_nothing_matching_is_unsorted(self):
        a = topics.assign(ask("Paint the shed green?"), self.cat)
        self.assertEqual((a["id"], a["label"], a["source"]), (topics.UNSORTED, "Unsorted", "none"))

    def test_review_asks_match_on_their_text_too(self):
        self.assertEqual(topics.assign(ask("Meeting notes for the pantry crew: review 12 items"), self.cat)["id"],
                         "meeting-notes")


class GroupTests(unittest.TestCase):
    def test_groups_sort_by_their_most_pressing_oldest_ask(self):
        rows = [dict(ask("Merge path one", key="a"), priority=3, asked_at="2026-12-01T00:00:00Z"),
                dict(ask("Email pilot one", key="b"), priority=2, asked_at="2026-12-03T00:00:00Z"),
                dict(ask("Email pilot two", key="c"), priority=2, asked_at="2026-12-02T00:00:00Z"),
                dict(ask("Paint the shed", key="d"), priority=1, asked_at="2026-12-04T00:00:00Z")]
        groups = topics.group(rows, topics.DEFAULT_CATALOG)
        self.assertEqual([g["id"] for g in groups], [topics.UNSORTED, "email-pilot", "merge-path"])
        self.assertEqual([a["key"] for a in groups[1]["asks"]], ["c", "b"])

    def test_topics_sort_by_priority_and_age_never_by_order(self):

        rows = [dict(ask("Email pilot", key="old"), priority=2, asked_at="2026-12-01T00:00:00Z"),
                dict(ask("Merge path", key="new"), priority=2, order=1, asked_at="2026-12-02T00:00:00Z")]
        self.assertEqual([g["id"] for g in topics.group(rows, topics.DEFAULT_CATALOG)], ["email-pilot", "merge-path"])

    def test_order_breaks_ties_before_age(self):
        rows = [dict(ask("Email pilot x", key="x"), priority=2, order=2, asked_at="2026-12-01T00:00:00Z"),
                dict(ask("Email pilot y", key="y"), priority=2, order=1, asked_at="2026-12-02T00:00:00Z")]
        self.assertEqual([a["key"] for a in topics.group(rows, topics.DEFAULT_CATALOG)[0]["asks"]], ["y", "x"])

    def test_each_row_carries_its_assignment(self):
        g = topics.group([ask("Email pilot")], topics.DEFAULT_CATALOG)[0]
        self.assertEqual(g["asks"][0]["topic"]["source"], "alias")


if __name__ == "__main__":
    unittest.main()
