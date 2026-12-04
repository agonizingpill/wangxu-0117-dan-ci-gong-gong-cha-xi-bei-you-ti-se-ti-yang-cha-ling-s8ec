"""Behavioral coverage for trial placements and learned per-glaze rankings."""
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from math import sqrt

from runtime import storage
from runtime.errors import BusinessError
from tests import CupCase


class TrialRecordTests(CupCase):
    def test_records_same_sheet_pair_and_selection_with_then_deltas(self):
        self.rank()  # QUERY-FIRST / SLOT-L -> CUP-ALPHA, CUP-BETA
        recorded = self.call("trial.record", {
            "trial": "TRIAL-SEED", "snapshot": "QUERY-FIRST",
            "cup_a": "CUP-ALPHA", "cup_b": "CUP-BETA", "chosen": "CUP-BETA",
            "note": "展务挑了排后头的暖白杯",
        }, "operator")
        self.assertEqual(recorded["family"], "GLAZE-PALE")
        self.assertEqual(recorded["setting"], "TABLE-FRONT")
        self.assertEqual(recorded["vacancy"], "SLOT-L")
        self.assertEqual(recorded["cups"], ["CUP-ALPHA", "CUP-BETA"])
        self.assertEqual(recorded["chosen"], "CUP-BETA")
        self.assertEqual(recorded["state"], "active")
        self.assertEqual(recorded["recorded_by"], "operator")
        self.assertEqual(recorded["a_delta_e"], 0.0)
        self.assertEqual(recorded["a_height_delta"], 0.0)
        self.assertAlmostEqual(recorded["b_delta_e"], round(sqrt(1.18), 5), places=5)
        self.assertEqual(recorded["b_height_delta"], 2.0)
        self.assertEqual(recorded["delta_limit"], 3)
        self.assertEqual(recorded["height_limit"], 3)
        # The frozen feature block carries the same geometry vocabulary.
        self.assertEqual(recorded["b"]["delta_e"], recorded["b_delta_e"])
        self.assertEqual(recorded["features"]["CUP-BETA"]["height_ratio"], 2 / 3)

        viewed = self.call("trial.view", {"trial": "TRIAL-SEED"}, "viewer")
        self.assertEqual(viewed["chosen"], "CUP-BETA")
        listing = self.call("trial.list", {"family": "GLAZE-PALE"}, "viewer")
        self.assertEqual([row["trial"] for row in listing["trials"]], ["TRIAL-SEED"])

    def test_record_rejects_bad_pair_choice_and_unknown_sheet(self):
        self.rank()
        base = {"trial": "TRIAL-BAD", "snapshot": "QUERY-FIRST",
                "cup_a": "CUP-ALPHA", "cup_b": "CUP-BETA"}
        self.deny("trial.record", {**base, "chosen": "CUP-OTHER"}, "trial_choice", "operator")
        self.deny("trial.record", {**base, "trial": "TRIAL-SAME", "cup_b": "CUP-ALPHA",
                                   "chosen": "CUP-ALPHA"}, "trial_pair", "operator")
        self.deny("trial.record", {**base, "trial": "TRIAL-NO-SHEET", "snapshot": "MISSING",
                                   "chosen": "CUP-ALPHA"}, "snapshot_missing", "operator")
        # A cup absent from the truncated candidate sheet cannot be the pair.
        self.call("match.rank", {"setting": "TABLE-FRONT", "vacancy": "SLOT-L",
                                 "snapshot": "QUERY-ONE", "limit": 1})
        self.deny("trial.record", {
            "trial": "TRIAL-CUTOFF", "snapshot": "QUERY-ONE",
            "cups": ["CUP-ALPHA", "CUP-BETA"], "chosen": "CUP-BETA",
        }, "trial_cup_not_on_snapshot", "operator")
        self.assertEqual(self.call("trial.list", {"family": "GLAZE-PALE"})["count"], 0)

    def test_viewer_cannot_record_but_operator_can_with_aliases(self):
        self.rank()
        body = {"trial": "TRIAL-ALIAS", "snapshot": "QUERY-FIRST",
                "cups": ["CUP-ALPHA", "CUP-BETA"], "chosen": "CUP-BETA"}
        self.deny("trial.log", body, "forbidden", "viewer")
        recorded = self.call("trial.create", body, "operator")
        self.assertEqual(recorded["state"], "active")
        # Duplicate record code conflicts through the domain guard.
        self.deny("trial.add", body, "trial_exists", "operator")


class LearnedRankingTests(CupCase):
    def trade_fixture(self):
        self.call("tea.setting", {"setting": "TABLE-TRIAL", "label": "试摆学排序展台"})
        vacancy = self.figures(
            setting="TABLE-TRIAL", vacancy="SLOT-TRADE",
            lightness=80, a_axis=0, b_axis=0, height_mm=65,
            delta_limit=2, height_limit=5, intake_ref="INTAKE-TRADE",
            note="色差与高度此消彼长的试摆空位")
        self.call("tea.vacancy", vacancy, "operator")
        # Color-exact but 5 mm tall: original score 0.25 (rank 1).
        self.call("stock.add", self.figures(
            cup="CUP-COLOR", revision=1, physical_mark="MARK-COLOR",
            lightness=80, a_axis=0, b_axis=0, height_mm=70), "operator")
        # Height-exact but dE=1: original score 0.5 (rank 2, picked later).
        self.call("stock.add", self.figures(
            cup="CUP-HEIGHT", revision=1, physical_mark="MARK-HEIGHT",
            lightness=81, a_axis=0, b_axis=0, height_mm=65), "operator")
        # Never trial-placed; still qualified and stays last under the learned key.
        self.call("stock.add", self.figures(
            cup="CUP-FREE", revision=1, physical_mark="MARK-FREE",
            lightness=80.8, a_axis=0, b_axis=0, height_mm=69), "operator")

    def rank_trade(self, snapshot):
        return self.call("match.rank", {
            "setting": "TABLE-TRIAL", "vacancy": "SLOT-TRADE", "snapshot": snapshot})

    def test_learned_method_reorders_only_qualified_cups_and_keeps_untrialed(self):
        self.trade_fixture()
        original = self.rank_trade("SNAP-ORIG")
        self.assertEqual([row["cup"] for row in original["candidates"]],
                         ["CUP-COLOR", "CUP-HEIGHT", "CUP-FREE"])
        self.assertEqual(original["ranking_method"]["kind"], "original")
        self.assertIsNone(original["rank_method"])

        trial = self.call("trial.record", {
            "trial": "TRIAL-TRADE", "snapshot": "SNAP-ORIG",
            "cup_a": "CUP-COLOR", "cup_b": "CUP-HEIGHT", "chosen": "CUP-HEIGHT",
        }, "operator")
        self.assertEqual(trial["b_delta_e"], 1.0)
        self.assertEqual(trial["a_height_delta"], 5.0)

        published = self.call("ranking.publish", {
            "family": "GLAZE-PALE", "method": "RANK-PALE-LEARNED"})
        self.assertEqual(published["status"], "published")
        self.assertEqual(published["revision"], 1)
        self.assertEqual(published["sources"], ["TRIAL-TRADE"])
        self.assertGreater(published["height_weight"], 0.5)
        self.assertEqual(published["color_weight"], 1.0)

        learned = self.rank_trade("SNAP-LEARNED")
        order = [row["cup"] for row in learned["candidates"]]
        # The staff's later pick now leads; the never-trialed cup is still ranked.
        self.assertEqual(order, ["CUP-HEIGHT", "CUP-COLOR", "CUP-FREE"])
        self.assertEqual(learned["rank_method"], "RANK-PALE-LEARNED")
        self.assertEqual(learned["ranking_method"]["code"], "RANK-PALE-LEARNED")
        chosen_row = next(row for row in learned["candidates"] if row["cup"] == "CUP-HEIGHT")
        self.assertLess(chosen_row["distance"],
                        next(row for row in learned["candidates"] if row["cup"] == "CUP-COLOR")["distance"])
        # Only qualified cups are present; the seed's excluded cups never appear.
        self.assertNotIn("CUP-DARK", order)
        self.assertNotIn("CUP-SHINY", order)

        current = self.call("ranking.current", {"family": "GLAZE-PALE"}, "viewer")
        self.assertFalse(current["using_original_rules"])
        self.assertEqual(current["active"]["code"], "RANK-PALE-LEARNED")

        # The old candidate sheet keeps its historical order and the method used.
        archive = self.call("match.snapshot", {"snapshot": "SNAP-LEARNED"}, "viewer")
        self.assertEqual([row["cup"] for row in archive["candidates"]], order)
        self.assertEqual(archive["ranking_method"]["code"], "RANK-PALE-LEARNED")
        viewed = self.call("match.view", {"snapshot": "SNAP-LEARNED"})
        self.assertEqual([row["cup"] for row in viewed["current_candidates"]], order)
        verified = self.call("match.verify", {"snapshot": "SNAP-LEARNED"})
        self.assertTrue(verified["matches_measurements"])

    def test_withdraw_cascades_invalidation_and_falls_back_to_original_rules(self):
        self.trade_fixture()
        self.rank_trade("SNAP-ORIG")
        self.call("trial.record", {
            "trial": "TRIAL-TRADE", "snapshot": "SNAP-ORIG",
            "cups": ["CUP-COLOR", "CUP-HEIGHT"], "chosen": "CUP-HEIGHT"})
        self.call("ranking.publish", {"family": "GLAZE-PALE", "method": "RANK-PALE-ONE"})
        learned = self.rank_trade("SNAP-LEARNED")
        self.assertEqual([r["cup"] for r in learned["candidates"]][0], "CUP-HEIGHT")

        withdrawn = self.call("trial.withdraw", {"trial": "TRIAL-TRADE", "reason": "展务撤摆"},
                              "operator")
        self.assertEqual(withdrawn["state"], "withdrawn")
        self.assertEqual(withdrawn["invalidated_methods"], ["RANK-PALE-ONE"])
        self.assertTrue(withdrawn["using_original_rules"])

        current = self.call("ranking.current", {"family": "GLAZE-PALE"})
        self.assertTrue(current["using_original_rules"])
        self.assertIsNone(current["active"])
        self.assertEqual(current["ranking"]["height_weight"], 0.25)

        fallback = self.rank_trade("SNAP-FALLBACK")
        self.assertEqual([r["cup"] for r in fallback["candidates"]],
                         ["CUP-COLOR", "CUP-HEIGHT", "CUP-FREE"])
        self.assertEqual(fallback["ranking_method"]["kind"], "original")

        # The historical learned sheet is still queryable with its old method.
        archive = self.call("match.archive", {"snapshot": "SNAP-LEARNED"})
        self.assertEqual([r["cup"] for r in archive["results"]["candidates"]],
                         ["CUP-HEIGHT", "CUP-COLOR", "CUP-FREE"])
        self.assertEqual(archive["rank_method"], "RANK-PALE-ONE")
        methods = self.call("trial.view", {"trial": "TRIAL-TRADE"})
        self.assertEqual(methods["methods"][0]["status"], "invalid")

        # With no active evidence a fresh publication is refused; after a new
        # trial the family can be recomputed and go live again.
        self.deny("ranking.publish", {"family": "GLAZE-PALE", "method": "RANK-PALE-EMPTY"},
                  "ranking_no_evidence")
        self.call("trial.record", {
            "trial": "TRIAL-AGAIN", "snapshot": "SNAP-ORIG",
            "cup_a": "CUP-COLOR", "cup_b": "CUP-HEIGHT", "chosen": "CUP-HEIGHT"})
        republished = self.call("rank.publish", {"family": "GLAZE-PALE"}, "admin")
        self.assertEqual(republished["record_count"], 1)
        self.assertEqual(republished["sources"], ["TRIAL-AGAIN"])
        relearned = self.rank_trade("SNAP-RELEARN")
        self.assertEqual([r["cup"] for r in relearned["candidates"]],
                         ["CUP-HEIGHT", "CUP-COLOR", "CUP-FREE"])

    def test_draft_publish_rechecks_sources_and_unknown_family_is_404(self):
        self.trade_fixture()
        self.rank_trade("SNAP-ORIG")
        self.call("trial.record", {
            "trial": "TRIAL-DRAFT", "snapshot": "SNAP-ORIG",
            "cup_a": "CUP-COLOR", "cup_b": "CUP-HEIGHT", "chosen": "CUP-HEIGHT"})
        draft = self.call("ranking.learn", {"family": "GLAZE-PALE", "method": "RANK-DRAFT"})
        self.assertEqual(draft["status"], "draft")
        self.assertEqual(draft["sources"], ["TRIAL-DRAFT"])
        self.call("trial.withdraw", {"trial": "TRIAL-DRAFT"}, "operator")
        self.deny("ranking.publish", {"method": "RANK-DRAFT", "family": "GLAZE-PALE"},
                  "ranking_invalid")
        self.deny("ranking.current", {"family": "GLAZE-NOPE"}, "family_missing")

    def test_publish_draft_without_family_derives_it_and_trial_alias_works(self):
        self.trade_fixture()
        self.rank_trade("SNAP-ORIG")
        self.call("trial.record", {
            "trial_id": "TRIAL-ALIAS", "snapshot_id": "SNAP-ORIG",
            "cup_a": "CUP-COLOR", "cup_b": "CUP-HEIGHT", "chosen": "CUP-HEIGHT"})
        self.call("ranking.learn", {"family": "GLAZE-PALE", "method_code": "RANK-DRAFT2"})
        published = self.call("trial.publish", {"method": "RANK-DRAFT2"}, "admin")
        self.assertEqual(published["family"], "GLAZE-PALE")
        self.assertEqual(published["status"], "published")
        ranked = self.rank_trade("SNAP-ALIAS")
        self.assertEqual([row["cup"] for row in ranked["candidates"]],
                         ["CUP-HEIGHT", "CUP-COLOR", "CUP-FREE"])


class TrialPublishConcurrencyTests(CupCase):
    def test_withdraw_and_publish_race_never_leave_withdrawn_source_live(self):
        setting = "TABLE-RACE"
        self.call("tea.setting", {"setting": setting, "label": "并发试摆展台"})
        self.call("tea.vacancy", self.figures(
            setting=setting, vacancy="SLOT-RACE", lightness=80, a_axis=0, b_axis=0,
            height_mm=65, delta_limit=2, height_limit=5, intake_ref="INTAKE-RACE",
            note="并发撤回发布"), "operator")
        self.call("stock.add", self.figures(cup="CUP-RACE-COLOR", revision=1,
                                            physical_mark="MARK-RACE-COLOR", lightness=80,
                                            a_axis=0, b_axis=0, height_mm=70), "operator")
        self.call("stock.add", self.figures(cup="CUP-RACE-HEIGHT", revision=1,
                                            physical_mark="MARK-RACE-HEIGHT", lightness=81,
                                            a_axis=0, b_axis=0, height_mm=65), "operator")
        self.call("match.rank", {"setting": setting, "vacancy": "SLOT-RACE",
                                  "snapshot": "SNAP-RACE"})

        def one_round(index):
            trial_code = f"TRIAL-RACE-{index}"
            method_code = f"RANK-RACE-DRAFT-{index}"
            self.call("trial.record", {
                "trial": trial_code, "snapshot": "SNAP-RACE",
                "cup_a": "CUP-RACE-COLOR", "cup_b": "CUP-RACE-HEIGHT",
                "chosen": "CUP-RACE-HEIGHT"})
            self.call("ranking.learn", {"family": "GLAZE-PALE", "method": method_code})

            def withdraw():
                try:
                    result = self.call("trial.withdraw", {"trial": trial_code}, "operator")
                    return "withdraw", "ok", result["invalidated_methods"]
                except BusinessError as error:
                    return "withdraw", error.code, None

            def publish():
                try:
                    result = self.call("ranking.publish",
                                       {"family": "GLAZE-PALE", "method": method_code})
                    return "publish", "ok", result["status"]
                except BusinessError as error:
                    return "publish", error.code, None

            with ThreadPoolExecutor(max_workers=2) as pool:
                outcomes = list(pool.map(lambda fn: fn(), (withdraw, publish)))
            return outcomes

        for index in range(5):
            outcomes = one_round(index)
            codes = {kind: status for kind, status, _ in outcomes}
            self.assertIn(codes["withdraw"], ("ok", "trial_withdrawn"))
            self.assertIn(codes["publish"], ("ok", "ranking_invalid", "ranking_source_withdrawn"))

        # Global invariant: no published method may reference a withdrawn record.
        with storage.transaction(self.path, write=False) as conn:
            leaked = conn.execute(
                "SELECT COUNT(*) FROM rank_methods m "
                "JOIN rank_method_sources s ON s.method=m.code "
                "JOIN trial_records t ON t.code=s.trial "
                "WHERE m.status='published' AND t.state='withdrawn'"
            ).fetchone()[0]
            live = conn.execute(
                "SELECT COUNT(*) FROM rank_current c JOIN rank_methods m ON m.code=c.method "
                "WHERE m.status='published'"
            ).fetchone()[0]
        self.assertEqual(leaked, 0)
        self.assertLessEqual(live, 1)
        current = self.call("ranking.current", {"family": "GLAZE-PALE"})
        if current["active"] is not None:
            self.assertTrue(all(
                self.call("trial.view", {"trial": code})["state"] == "active"
                for code in current["active"]["sources"]))


class TrialConsoleTests(CupCase):
    def _build_trade(self):
        self.call("tea.setting", {"setting": "TABLE-CLI", "label": "控制台试摆展台"})
        self.call("tea.vacancy", self.figures(
            setting="TABLE-CLI", vacancy="SLOT-CLI", lightness=80, a_axis=0, b_axis=0,
            height_mm=65, delta_limit=2, height_limit=5, intake_ref="INTAKE-CLI",
            note="控制台学习流程"), "operator")
        self.call("stock.add", self.figures(cup="CUP-CLI-COLOR", revision=1,
                                            physical_mark="MARK-CLI-COLOR", lightness=80,
                                            a_axis=0, b_axis=0, height_mm=70), "operator")
        self.call("stock.add", self.figures(cup="CUP-CLI-HEIGHT", revision=1,
                                            physical_mark="MARK-CLI-HEIGHT", lightness=81,
                                            a_axis=0, b_axis=0, height_mm=65), "operator")
        self.call("match.rank", {"setting": "TABLE-CLI", "vacancy": "SLOT-CLI",
                                  "snapshot": "SNAP-CLI-0"})

    def cli(self, operation, body, role="admin"):
        command = [sys.executable, "-m", "app", "--database", str(self.path), "call",
                   operation, "--body", json.dumps(body), "--role", role]
        result = subprocess.run(command, capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_cli_drives_record_publish_and_learned_rank(self):
        self._build_trade()
        recorded = self.cli("trial.record", {
            "trial": "TRIAL-CLI-1", "snapshot": "SNAP-CLI-0",
            "cup_a": "CUP-CLI-COLOR", "cup_b": "CUP-CLI-HEIGHT",
            "chosen": "CUP-CLI-HEIGHT"}, "operator")
        self.assertEqual(recorded["chosen"], "CUP-CLI-HEIGHT")
        published = self.cli("ranking.publish", {
            "family": "GLAZE-PALE", "method": "RANK-CLI-1"})
        self.assertEqual(published["status"], "published")
        ranked = self.cli("match.rank", {
            "setting": "TABLE-CLI", "vacancy": "SLOT-CLI", "snapshot": "SNAP-CLI-1"})
        self.assertEqual([row["cup"] for row in ranked["candidates"]],
                         ["CUP-CLI-HEIGHT", "CUP-CLI-COLOR"])
        archived = self.cli("match.snapshot", {"snapshot": "SNAP-CLI-1"}, "viewer")
        self.assertEqual(archived["rank_method"], "RANK-CLI-1")
        withdrawn = self.cli("trial.withdraw", {"trial": "TRIAL-CLI-1"}, "operator")
        self.assertIn("RANK-CLI-1", withdrawn["invalidated_methods"])
        fallback = self.cli("match.rank", {
            "setting": "TABLE-CLI", "vacancy": "SLOT-CLI", "snapshot": "SNAP-CLI-2"})
        self.assertEqual([row["cup"] for row in fallback["candidates"]],
                         ["CUP-CLI-COLOR", "CUP-CLI-HEIGHT"])
