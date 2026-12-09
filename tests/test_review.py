"""Audience-weighted reach review: per-session language coverage, rosters and versions."""
import time

from service.codec import encode
from service.scenario import load_steps, play
from tests.test_cycle import FIXTURES, EvidenceCase


class ReachReviewTests(EvidenceCase):
    def entry(self, locale="zh-cn", viewers=1, screen="seat-lcd7", control="remote",
              firmware=26, languages=None, actor=None):
        item = {"screen": screen, "control": control, "firmware": firmware,
                "locale": locale, "viewers": viewers}
        if languages is not None:
            item["languages"] = languages
        if actor is not None:
            item["actor"] = actor
        return item

    def open_session(self, entries, session="show-1", rosters=None, **overrides):
        sources = rosters or [{"source": "booking-tonight", "kind": "booking", "entries": entries}]
        data = {"shelf": "reading-room", "session": session, "actor": "lead-reader",
                "venue": "dawn-studio", "channel": "audience-help", "rosters": sources}
        return self.call("open-reach-session", data | overrides)

    def run_review(self, session="show-1", actor="lead-reader"):
        return self.call("run-reach-review",
                         {"shelf": "reading-room", "session": session, "actor": actor})

    def show_review(self, session="show-1", actor="lead-reader", **extra):
        return self.call("show-reach-review",
                         {"shelf": "reading-room", "session": session, "actor": actor} | extra)

    def grant_viewer(self, actor, **changes):
        grant = self.sample["grant"] | {"actor": actor, "role": "visitor"}
        return self.call("register-audience", grant | changes)

    def language(self, report, locale):
        return next(item for item in report["languages"] if item["locale"] == locale)

    def test_documented_rehearsal_scenario(self):
        result = play(self.app, load_steps(FIXTURES / "review.json"))
        self.assertEqual(result["passed"], 18)

    def test_weighted_coverage_counts_each_screen_language_once(self):
        self.seed()
        self.open_session([self.entry("zh-cn", viewers=100), self.entry("en", viewers=50)])
        report = self.run_review()
        zh, en = self.language(report, "zh-cn"), self.language(report, "en")
        self.assertEqual((zh["viewers"], zh["readable"], zh["unreachable"]), (100, 100, 0))
        self.assertEqual(zh["coverage"], 1.0)
        self.assertEqual(zh["screens"], {"listed": 1, "readable": 1, "coverage": 1.0})
        self.assertEqual((en["viewers"], en["readable"], en["unreachable"]), (50, 0, 50))
        self.assertEqual(en["coverage"], 0.0)
        self.assertEqual(en["unreachable_reasons"], {"guide_incomplete": 50})
        self.assertEqual(report["totals"]["viewers"], 150)
        self.assertEqual(report["totals"]["readable"], 100)
        self.assertEqual(report["totals"]["unreachable"], 50)
        self.assertEqual(report["totals"]["coverage"], round(100 / 150, 4))
        self.assertEqual(report["totals"]["screens"], {"listed": 2, "readable": 1, "coverage": 0.5})

    def test_report_never_contains_original_text(self):
        self.seed()
        self.open_session([self.entry("zh-cn", viewers=3)])
        report = self.run_review()
        serialized = encode(report)
        for record in (row["record"] for row in self.sample["initial"]["rows"][:3]):
            self.assertNotIn(record["instruction"], serialized)
            self.assertNotIn(record["quotation"], serialized)
            self.assertNotIn(record["heading"], serialized)

    def test_duplicate_material_cannot_raise_same_session_coverage(self):
        self.seed()
        self.open_session([self.entry("zh-cn", viewers=40), self.entry("en", viewers=10)])
        first = self.run_review()
        rows = [row | {"document": row["document"] + "-copy"}
                for row in self.sample["initial"]["rows"][:3]]
        self.patch("duplicate-edition", rows)
        second = self.run_review()
        self.assertEqual(second["version"], 2)
        self.assertTrue(second["computed"])
        self.assertEqual(second["languages"], first["languages"])
        self.assertEqual(second["totals"], first["totals"])
        self.assertEqual(second["totals"]["coverage"], first["totals"]["coverage"])

    def test_unpublished_and_historical_copies_stay_out_of_coverage(self):
        self.seed()
        self.open_session([self.entry("zh-cn", viewers=40), self.entry("en", viewers=10)])
        first = self.run_review()
        rows = [row | {"document": row["document"] + "-draft"}
                for row in self.sample["initial"]["rows"][:3]]
        shelf = self.sample["request"]["shelf"]
        self.action("stage", {"shelf": shelf, "edition": "draft-copies",
                              "expected_generation": 1, "rows": rows})
        second = self.run_review()
        self.assertFalse(second["computed"])
        self.assertEqual(second["version"], first["version"])
        self.assertEqual(second["totals"], first["totals"])

    def test_correction_invalidates_old_paths_but_keeps_history(self):
        self.seed()
        self.open_session([self.entry("zh-cn", viewers=30)])
        first = self.run_review()
        self.assertEqual(self.language(first, "zh-cn")["readable"], 30)
        self.amend("correction-slip", {"heading": "确认方式说明", "quotation": "内部更正页。",
                                       "step": "confirm", "instruction": "使用屏幕侧键确认语言。"})
        second = self.run_review()
        self.assertEqual(second["version"], 2)
        zh = self.language(second, "zh-cn")
        self.assertEqual((zh["readable"], zh["unreachable"]), (0, 30))
        self.assertEqual(zh["unreachable_reasons"], {"guide_conflict": 30})
        old = self.show_review(version=1)
        self.assertFalse(old["current"])
        self.assertEqual(self.language(old, "zh-cn")["readable"], 30)
        latest = self.show_review()
        self.assertTrue(latest["current"])
        self.assertEqual(latest["version"], 2)

    def test_rerun_same_session_adds_no_new_version(self):
        self.seed()
        self.open_session([self.entry("zh-cn", viewers=12)])
        first = self.run_review()
        second = self.run_review()
        self.assertTrue(first["computed"])
        self.assertFalse(second["computed"])
        self.assertEqual((first["version"], second["version"]), (1, 1))
        self.assertEqual(self.show_review()["version"], 1)

    def test_failed_run_keeps_previous_version_queryable(self):
        self.seed()
        self.grant_viewer("second-operator")
        self.open_session([self.entry("zh-cn", viewers=8)])
        first = self.run_review()
        self.call("revoke-audience", {"shelf": "reading-room", "actor": "lead-reader",
                                      "expected_epoch": 1})
        self.expect_error("run-reach-review",
                          {"shelf": "reading-room", "session": "show-1", "actor": "lead-reader"},
                          403, "profile_unavailable")
        kept = self.show_review(actor="second-operator")
        self.assertEqual(kept["version"], first["version"])
        self.assertTrue(kept["current"])
        self.assertEqual(kept["totals"], first["totals"])

    def test_depermissioned_viewers_only_count_unreachable(self):
        self.seed()
        self.grant_viewer("viewer-ok")
        self.grant_viewer("viewer-revoked")
        self.grant_viewer("viewer-expiring", expires=15)
        self.grant_viewer("viewer-desk", channels=["usher-desk"])
        self.call("revoke-audience", {"shelf": "reading-room", "actor": "viewer-revoked",
                                      "expected_epoch": 1})
        self.call("advance-evidence-clock", {"shelf": "reading-room", "expected": 10, "clock": 15})
        self.open_session([
            self.entry("zh-cn", viewers=10, actor="viewer-ok"),
            self.entry("zh-cn", viewers=5, actor="viewer-revoked"),
            self.entry("zh-cn", viewers=6, actor="viewer-expiring"),
            self.entry("zh-cn", viewers=4, actor="viewer-desk"),
            self.entry("zh-cn", viewers=7, actor="viewer-ghost"),
            self.entry("zh-cn", viewers=8),
        ])
        report = self.run_review()
        zh = self.language(report, "zh-cn")
        self.assertEqual((zh["viewers"], zh["readable"], zh["unreachable"]), (40, 18, 22))
        self.assertEqual(zh["unreachable_reasons"],
                         {"channel_denied": 4, "profile_unavailable": 18})

    def test_scope_denied_viewers_are_unreachable_and_text_stays_out(self):
        self.seed()
        self.grant_viewer("viewer-member", scopes=["published", "closed"])
        self.grant_viewer("viewer-plain")
        self.amend("bulletin-3", {}, source_index=2, outer={"scope": "closed"})
        self.open_session([
            self.entry("zh-cn", viewers=5, actor="viewer-member"),
            self.entry("zh-cn", viewers=6, actor="viewer-plain"),
            self.entry("zh-cn", viewers=7),
        ])
        report = self.run_review()
        zh = self.language(report, "zh-cn")
        self.assertEqual((zh["readable"], zh["unreachable"]), (12, 6))
        self.assertEqual(zh["unreachable_reasons"], {"scope_denied": 6})
        self.assertNotIn("按中间确认键保存。", encode(report))

    def test_backup_language_only_counts_as_a_complete_set(self):
        self.seed()
        self.open_session([
            self.entry("en", viewers=10, languages=["zh-cn"]),
            self.entry("fr", viewers=5, languages=["en"]),
            self.entry("zh-cn", viewers=7),
        ])
        report = self.run_review()
        en = self.language(report, "en")
        self.assertEqual((en["readable"], en["fallback_readable"]), (10, 10))
        fr = self.language(report, "fr")
        self.assertEqual((fr["readable"], fr["unreachable"]), (0, 5))
        self.assertEqual(fr["unreachable_reasons"], {"guide_incomplete": 5})
        zh = self.language(report, "zh-cn")
        self.assertEqual((zh["readable"], zh["fallback_readable"]), (7, 0))

    def test_roster_selection_prefers_booking_and_marks_the_other_batch(self):
        self.seed()
        booking = {"source": "booking-tonight", "kind": "booking",
                   "entries": [self.entry("zh-cn", viewers=612)]}
        attendance = {"source": "attendance-last-week", "kind": "attendance",
                      "entries": [self.entry("zh-cn", viewers=540)]}
        created = self.open_session([], session="show-booking", rosters=[booking, attendance])
        self.assertFalse(created["replayed"])
        self.assertEqual(created["roster"]["selected"],
                         {"source": "booking-tonight", "kind": "booking", "viewers": 612})
        alternate = created["roster"]["alternates"][0]
        self.assertEqual(alternate["relation"], "underestimated")
        self.assertIn("低估", alternate["note"])
        self.assertIn("包场", alternate["note"])
        replay = self.open_session([], session="show-booking", rosters=[booking, attendance])
        self.assertTrue(replay["replayed"])
        swapped = {"source": "booking-tonight", "kind": "booking",
                   "entries": [self.entry("zh-cn", viewers=500)]}
        larger = {"source": "attendance-last-week", "kind": "attendance",
                  "entries": [self.entry("zh-cn", viewers=560)]}
        created = self.open_session([], session="show-attendance", rosters=[swapped, larger])
        self.assertEqual(created["roster"]["alternates"][0]["relation"], "overestimated")
        self.assertIn("高估", created["roster"]["alternates"][0]["note"])
        single = self.open_session([], session="show-single", rosters=[attendance])
        self.assertEqual(single["roster"]["selected"]["kind"], "attendance")
        self.assertEqual(single["roster"]["alternates"], [])

    def test_session_rosters_are_immutable(self):
        self.seed()
        self.open_session([self.entry("zh-cn", viewers=3)])
        self.expect_error("open-reach-session",
                          {"shelf": "reading-room", "session": "show-1", "actor": "lead-reader",
                           "venue": "dawn-studio", "channel": "audience-help",
                           "rosters": [{"source": "booking-tonight", "kind": "booking",
                                        "entries": [self.entry("zh-cn", viewers=4)]}]},
                          409, "session_conflict")
        self.expect_error("open-reach-session",
                          {"shelf": "reading-room", "session": "show-2", "actor": "lead-reader",
                           "venue": "dawn-studio", "channel": "audience-help",
                           "rosters": [{"source": "booking-tonight", "kind": "booking",
                                        "entries": [self.entry("zh-cn"), self.entry("zh-cn")]}]},
                          422, "invalid_action_input")

    def test_review_requires_valid_operator_and_known_session(self):
        self.seed()
        self.expect_error("run-reach-review",
                          {"shelf": "reading-room", "session": "show-1", "actor": "ghost"},
                          403, "profile_unavailable")
        self.expect_error("run-reach-review",
                          {"shelf": "reading-room", "session": "show-1", "actor": "lead-reader"},
                          404, "session_unknown")
        self.open_session([self.entry("zh-cn", viewers=3)])
        self.expect_error("show-reach-review",
                          {"shelf": "reading-room", "session": "show-1", "actor": "lead-reader"},
                          404, "review_unknown")
        self.run_review()
        self.expect_error("show-reach-review",
                          {"shelf": "reading-room", "session": "show-1", "actor": "lead-reader",
                           "version": 9},
                          404, "review_unknown")

    def test_rehearsal_eight_languages_612_viewers_returns_within_five_seconds(self):
        self.seed()
        locales = ["zh-cn", "en", "ja", "ko", "fr", "de", "es", "ar"]
        screens = ["seat-1", "seat-2", "seat-3", "seat-4"]
        rows = []
        for screen in screens:
            for locale in locales:
                for step in ("open", "select", "confirm"):
                    if locale == "ar" and step == "confirm":
                        continue
                    rows.append({"operation": "upsert", "scope": "published", "starts": 10,
                                 "until": 100, "document": f"{screen}-{locale}-{step}",
                                 "record": {"heading": f"{locale}{step}", "quotation": f"{locale}{step}原文。",
                                            "venue": "dawn-studio", "screen": screen, "control": "remote",
                                            "stage": "changing-language", "locale": locale,
                                            "phase": [20, 45], "step": step,
                                            "instruction": f"{locale}{step}原文。",
                                            "track": "evening-guide"}})
        self.assertEqual(len(rows), 92)
        self.patch("gala-edition", rows)
        entries, attendance = [], []
        for position, (screen, locale) in enumerate(
                (screen, locale) for screen in screens for locale in locales):
            entries.append(self.entry(locale, viewers=20 if position < 4 else 19, screen=screen))
            attendance.append(self.entry(locale, viewers=16, screen=screen))
        self.assertEqual(sum(item["viewers"] for item in entries), 612)
        self.open_session([], session="gala-night", rosters=[
            {"source": "booking-tonight", "kind": "booking", "entries": entries},
            {"source": "attendance-last-week", "kind": "attendance", "entries": attendance}])
        started = time.monotonic()
        report = self.run_review("gala-night")
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 5.0)
        self.assertEqual(len(report["languages"]), 8)
        self.assertEqual(report["totals"]["viewers"], 612)
        self.assertEqual(report["totals"]["readable"], 536)
        self.assertEqual(report["totals"]["unreachable"], 76)
        ar = self.language(report, "ar")
        self.assertEqual((ar["readable"], ar["unreachable"]), (0, 76))
        self.assertEqual(ar["unreachable_reasons"], {"guide_incomplete": 76})
        self.assertEqual(report["roster"]["selected"]["viewers"], 612)
        self.assertEqual(report["roster"]["alternates"][0]["relation"], "underestimated")
        self.assertFalse(self.run_review("gala-night")["computed"])
