"""Synthetic-only scorer checks. No fixtures, footage, models or old studies."""

from copy import deepcopy
import json
import math
import unittest

from src.shot_contest.scorer import compare, score


def scheduled(*ids):
    return [{"shot_id": shot, "game_id": game} for shot, game in ids]


def ref(shot="s", game="g", names=("A",), *, accepted=True, action=None,
        excluded=(), complete=True, anonymous=False, release=(100, 150)):
    return {"shot_id": shot, "game_id": game, "accepted": accepted,
            "action": action or ("positive" if names or anonymous else "negative"),
            "named_positive": list(names), "named_excluded": list(excluded),
            "actor_set_complete": complete, "anonymous_positive": anonymous,
            "release_ms": list(release) if release is not None else None}


def pred(shot="s", game="g", names=("A",), *, status="complete", answer=None,
         unnamed=False, complete=True, release=(100, 150)):
    return {"shot_id": shot, "game_id": game, "status": status,
            "answer": answer or ("challenge" if names or unnamed else "none"),
            "named_challengers": list(names), "unnamed_challenge": unnamed,
            "set_complete": complete,
            "release_ms": list(release) if release is not None else None}


def abstain(shot="s", game="g", *, status="complete", release=None):
    return pred(shot, game, (), status=status, answer="abstain", complete=False, release=release)


class ScoringTests(unittest.TestCase):
    def test_empty_denominators_are_null_and_json_serializable(self):
        result = score([], [], [])
        self.assertEqual(result["counts"]["scheduled_shots"], 0)
        self.assertTrue(all(m["rate"] is None for m in result["metrics"].values()))
        self.assertTrue(all(s["status"] == "inconclusive" for s in result["provisional_screens"].values()))
        json.dumps(result, allow_nan=False)

    def test_partial_reference_uses_supported_excluded_and_unverified_names(self):
        result = score(scheduled(("s", "g")),
                       [ref(complete=False, excluded=("B",))],
                       [pred(names=("A", "B", "C"), complete=False)])
        row = result["shots"][0]
        self.assertEqual(row["supported_names"], ["A"])
        self.assertEqual(row["contradicted_names"], ["B"])
        self.assertEqual(row["unverified_names"], ["C"])
        self.assertEqual(result["metrics"]["named_precision"]["rate"], 0.5)
        self.assertEqual(result["metrics"]["supported_fraction_all_named"]["rate"], 1 / 3)
        self.assertFalse(row["exact_set_correct"])
        self.assertEqual(result["counts"]["additional_wrong_name_shots"], 1)

    def test_complete_positive_implies_unlisted_named_claim_is_wrong(self):
        result = score(scheduled(("s", "g")), [ref()], [pred(names=("B",))])
        self.assertEqual(result["counts"]["contradicted_names"], 1)
        self.assertEqual(result["counts"]["missed_names"], 1)
        self.assertEqual(result["counts"]["wrong_player_substitution_shots"], 1)
        self.assertEqual(result["counts"]["additional_wrong_name_shots"], 0)

    def test_wrong_substitution_and_extra_credit_can_overlap_without_single_error_sum(self):
        result = score(scheduled(("s", "g")), [ref(names=("A", "B"))],
                       [pred(names=("A", "C"))])
        self.assertEqual(result["counts"]["wrong_player_substitution_shots"], 1)
        self.assertEqual(result["counts"]["additional_wrong_name_shots"], 1)
        self.assertEqual(result["counts"]["wrong_name_shots"], 1)
        self.assertEqual(result["metrics"]["named_recall"]["rate"], 0.5)

    def test_unaccepted_reference_does_not_supply_action_identity_or_timing_truth(self):
        result = score(scheduled(("s", "g")), [ref(accepted=False)], [pred()])
        self.assertEqual(result["counts"]["supported_names"], 0)
        self.assertEqual(result["counts"]["unverified_names"], 1)
        self.assertEqual(result["counts"]["named_reference_person_shots"], 0)
        self.assertEqual(result["counts"]["narrow_timing_reference_shots"], 0)
        self.assertEqual(result["counts"]["unaccepted_reference_shots"], 1)
        self.assertEqual(result["metrics"]["answer_coverage"]["rate"], 1)

    def test_missing_reference_is_unverified_and_keeps_scheduled_denominator(self):
        result = score(scheduled(("s", "g")), [], [pred()])
        self.assertEqual(result["counts"]["missing_reference_shots"], 1)
        self.assertEqual(result["counts"]["unverified_names"], 1)
        self.assertIsNone(result["metrics"]["named_recall"]["rate"])
        self.assertEqual(result["metrics"]["reference_action_coverage"]["rate"], 0)

    def test_partial_negative_is_not_complete_none(self):
        result = score(scheduled(("s", "g")),
                       [ref(names=(), complete=False, excluded=("A",))],
                       [pred(names=("A", "B"))])
        self.assertEqual(result["shots"][0]["contradicted_names"], ["A"])
        self.assertEqual(result["shots"][0]["unverified_names"], ["B"])
        self.assertEqual(result["counts"]["clear_none_reference_shots"], 0)
        self.assertEqual(result["counts"]["reference_action_known_shots"], 0)

    def test_accepted_unknown_can_exclude_specific_actor_without_global_negative(self):
        result = score(scheduled(("s", "g")),
                       [ref(names=(), action="unknown", complete=False, excluded=("B",))],
                       [pred(names=("A", "B"))])
        self.assertEqual(result["shots"][0]["unverified_names"], ["A"])
        self.assertEqual(result["shots"][0]["contradicted_names"], ["B"])
        self.assertEqual(result["counts"]["false_challenge_calls_on_clear_none"], 0)

    def test_anonymous_reference_does_not_make_unknown_named_actor_wrong_or_supported(self):
        result = score(scheduled(("s", "g")),
                       [ref(names=("A",), anonymous=True)], [pred(names=("A", "B"))])
        self.assertEqual(result["shots"][0]["supported_names"], ["A"])
        self.assertEqual(result["shots"][0]["unverified_names"], ["B"])
        self.assertFalse(result["shots"][0]["full_actor_set_assessable"])
        self.assertEqual(result["counts"]["anonymous_reference_positive_shots"], 1)

    def test_unnamed_prediction_recovers_action_assertion_not_named_identity(self):
        result = score(scheduled(("s", "g")), [ref()],
                       [pred(names=(), unnamed=True, complete=False)])
        self.assertEqual(result["counts"]["positive_action_calls_on_reference_positive"], 1)
        self.assertEqual(result["counts"]["unnamed_calls_on_reference_positive"], 1)
        self.assertEqual(result["counts"]["named_misses_with_positive_action_call"], 1)
        self.assertEqual(result["metrics"]["named_recall"]["rate"], 0)
        self.assertEqual(result["metrics"]["answer_coverage"]["rate"], 0)

    def test_unnamed_extra_is_contradicted_only_when_complete_named_set_is_already_covered(self):
        full = score(scheduled(("s", "g")), [ref()], [pred(unnamed=True)])
        partial = score(scheduled(("s", "g")), [ref(names=("A", "B"))], [pred(unnamed=True)])
        self.assertEqual(full["counts"]["definite_additional_unnamed_claim_shots"], 1)
        self.assertEqual(partial["counts"]["definite_additional_unnamed_claim_shots"], 0)
        self.assertEqual(full["counts"]["contradicted_names"], 0)

    def test_multiple_challengers_receive_person_denominator_and_complete_set_check(self):
        result = score(scheduled(("s", "g")), [ref(names=("A", "B"))], [pred()])
        self.assertEqual(result["metrics"]["named_recall"], {"numerator": 1, "denominator": 2, "rate": 0.5})
        self.assertFalse(result["shots"][0]["exact_set_correct"])
        self.assertEqual(result["strata"]["multiple"]["counts"]["scheduled_shots"], 1)

    def test_partial_prediction_gets_named_credit_but_not_exact_set(self):
        result = score(scheduled(("s", "g")), [ref()], [pred(complete=False)])
        self.assertEqual(result["counts"]["supported_names"], 1)
        self.assertEqual(result["counts"]["partial_answer_shots"], 1)
        self.assertFalse(result["shots"][0]["exact_set_correct"])

    def test_none_abstain_missing_input_failure_and_absence_are_separate(self):
        sched = scheduled(*[(str(i), "g") for i in range(5)])
        refs = [ref(str(i)) for i in range(5)]
        preds = [pred("0", names=()), abstain("1"),
                 abstain("2", status="missing_input"), abstain("3", status="technical_failure")]
        result = score(sched, refs, preds)
        c = result["counts"]
        self.assertEqual(c["explicit_false_none_shots"], 1)
        self.assertEqual(c["abstained_reference_positive_shots"], 1)
        self.assertEqual(c["failed_reference_positive_shots"], 3)
        self.assertEqual(c["missing_prediction_shots"], 1)
        self.assertEqual(c["missing_input_shots"], 1)
        self.assertEqual(c["technical_failure_shots"], 1)
        self.assertEqual(result["metrics"]["technical_completion"]["rate"], 2 / 5)
        self.assertEqual(result["metrics"]["answer_coverage"]["rate"], 1 / 5)
        self.assertEqual(result["metrics"]["named_recall"]["rate"], 0)

    def test_complete_negative_counts_named_and_unnamed_false_calls(self):
        sched = scheduled(*[(str(i), "g") for i in range(4)])
        refs = [ref(str(i), names=()) for i in range(4)]
        preds = [pred("0"), pred("1", names=(), unnamed=True),
                 pred("2", names=()), abstain("3")]
        result = score(sched, refs, preds)
        self.assertEqual(result["counts"]["false_challenge_calls_on_clear_none"], 2)
        self.assertEqual(result["counts"]["contradicted_names"], 1)
        self.assertEqual(result["metrics"]["clear_none_false_call_rate"]["rate"], 0.5)
        self.assertEqual(result["counts"]["exact_set_correct_shots"], 1)

    def test_exact_100ms_brackets_with_positive_overlap_pass_but_touch_does_not(self):
        cases = [((100, 200), (150, 250), True, "compatible"),
                 ((100, 200), (200, 300), False, "endpoint_touch_only"),
                 ((100, 200), (0, 100), False, "endpoint_touch_only"),
                 ((100, 200), (201, 250), False, "definitely_late"),
                 ((100, 200), (0, 99), False, "definitely_early")]
        for reference, prediction, expected, category in cases:
            with self.subTest(reference=reference, prediction=prediction):
                result = score(scheduled(("s", "g")), [ref(release=reference)], [pred(release=prediction)])
                self.assertEqual(result["shots"][0]["timing"]["compatible"], expected)
                self.assertEqual(result["shots"][0]["timing"]["category"], category)

    def test_point_wide_and_missing_reference_intervals_are_not_narrow_denominators(self):
        for release, category in ((None, "reference_missing"), ((100, 100), "reference_point"), ((100, 201), "reference_wide")):
            with self.subTest(release=release):
                result = score(scheduled(("s", "g")), [ref(release=release)], [pred()])
                self.assertEqual(result["counts"]["narrow_timing_reference_shots"], 0)
                self.assertEqual(result["shots"][0]["timing"]["category"], category)
                self.assertEqual(result["metrics"]["named_recall"]["rate"], 1)

    def test_unusable_prediction_intervals_lose_timing_and_joint_recovery(self):
        for prediction in (pred(release=None), pred(release=(100, 100)),
                           pred(release=(50, 151)), abstain(), abstain(status="technical_failure")):
            with self.subTest(prediction=prediction):
                result = score(scheduled(("s", "g")), [ref()], [prediction])
                self.assertEqual(result["metrics"]["timing_compatibility"]["denominator"], 1)
                self.assertEqual(result["metrics"]["timing_compatibility"]["rate"], 0)
                self.assertEqual(result["metrics"]["joint_timing_named_recall"]["rate"], 0)

    def test_correct_names_at_wrong_time_do_not_pass_joint_measure(self):
        result = score(scheduled(("s", "g")), [ref()], [pred(release=(500, 550))])
        self.assertEqual(result["metrics"]["named_recall"]["rate"], 1)
        self.assertEqual(result["metrics"]["joint_timing_named_recall"]["rate"], 0)
        self.assertEqual(result["metrics"]["joint_verified_yield"]["rate"], 0)
        self.assertEqual(result["counts"]["gross_timing_gap_over_250ms_shots"], 1)

    def test_action_abstention_can_preserve_completed_automatic_timing(self):
        result = score(scheduled(("s", "g")), [ref()], [abstain(release=(100, 150))])
        self.assertEqual(result["metrics"]["timing_compatibility"]["rate"], 1)
        self.assertEqual(result["metrics"]["joint_timing_named_recall"]["rate"], 0)

    def test_input_is_not_mutated(self):
        inputs = (scheduled(("s", "g")), [ref()], [pred()])
        before = deepcopy(inputs)
        score(*inputs)
        self.assertEqual(inputs, before)

    def test_small_perfect_result_remains_inconclusive_where_evidence_is_small(self):
        result = score(scheduled(("s", "g")), [ref()], [pred()])
        self.assertEqual(len(result["provisional_screens"]), 7)
        self.assertEqual(result["provisional_screens"]["named_precision"]["status"], "inconclusive")
        self.assertEqual(result["provisional_screens"]["named_recall"]["status"], "inconclusive")
        self.assertEqual(result["provisional_screens"]["timing_compatibility"]["status"], "inconclusive")
        self.assertEqual(result["provisional_screens"]["answer_coverage"]["status"], "meets_proposed_screen")

    def test_per_game_zero_denominator_is_excluded_from_equal_game_average(self):
        result = score(scheduled(("a", "g1"), ("b", "g2")),
                       [ref("a", "g1"), ref("b", "g2", names=())],
                       [pred("a", "g1"), pred("b", "g2", names=())])
        self.assertIsNone(result["per_game"]["g2"]["metrics"]["named_recall"]["rate"])
        self.assertEqual(result["equal_game_weight"]["named_recall"], {"rate": 1, "contributing_games": 1})

    def test_validation_rejects_duplicate_extra_and_mismatched_shot_identifiers(self):
        cases = [(scheduled(("s", "g"), ("s", "g")), [], []),
                 (scheduled(("s", "g")), [ref(), ref()], []),
                 (scheduled(("s", "g")), [], [pred(), pred()]),
                 (scheduled(("s", "g")), [ref("extra")], []),
                 (scheduled(("s", "g")), [], [pred("extra")]),
                 (scheduled(("s", "g")), [ref(game="wrong")], []),
                 (scheduled(("s", "g")), [], [pred(game="wrong")])]
        for case in cases:
            with self.subTest(case=case):
                with self.assertRaises(ValueError):
                    score(*case)

    def test_validation_rejects_nonfinite_reversed_or_boolean_intervals(self):
        for release in ((1, 0), (math.nan, 2), (0, math.inf), (False, 1)):
            with self.subTest(release=release):
                with self.assertRaises(ValueError):
                    score(scheduled(("s", "g")), [ref()], [pred(release=release)])
                with self.assertRaises(ValueError):
                    score(scheduled(("s", "g")), [ref(release=release)], [pred()])

    def test_validation_rejects_contradictory_schema(self):
        bad_predictions = [pred(names=("A", "A")), pred(answer="none"),
                           pred(names=(), answer="challenge"),
                           pred(names=(), complete=False), pred(status="technical_failure"),
                           pred(names=(), answer="abstain", complete=True)]
        bad_references = [ref(excluded=("A",)), ref(names=("A", "A")),
                          ref(action="unknown"), ref(names=(), action="positive"),
                          ref(names=(), action="unknown", complete=True)]
        for p in bad_predictions:
            with self.subTest(prediction=p):
                with self.assertRaises(ValueError):
                    score(scheduled(("s", "g")), [ref()], [p])
        for r in bad_references:
            with self.subTest(reference=r):
                with self.assertRaises(ValueError):
                    score(scheduled(("s", "g")), [r], [pred()])


def larger_synthetic_study():
    sched, refs, main, nearest = [], [], [], []
    for game_index in range(6):
        game = f"synthetic-game-{game_index}"
        for shot_index in range(40):
            shot = f"{game}-shot-{shot_index}"
            names = ("A",) if shot_index < 30 else ()
            sched.append({"shot_id": shot, "game_id": game})
            refs.append(ref(shot, game, names))
            main.append(pred(shot, game, names))
            nearest.append(pred(shot, game, ("A",)))
    return sched, refs, main, nearest


class ComparisonTests(unittest.TestCase):
    def test_seven_absolute_screens_and_evidence_minima_have_counts(self):
        sched, refs, main, _ = larger_synthetic_study()
        result = score(sched, refs, main)
        self.assertEqual(result["evidence"]["named_reference_person_shots"], 180)
        self.assertEqual(result["evidence"]["complete_clear_none_shots"], 60)
        self.assertEqual(result["evidence"]["narrow_timing_named_person_shots"], 180)
        self.assertTrue(all(s["status"] == "meets_proposed_screen" for s in result["provisional_screens"].values()))

    def test_assessability_guard_prevents_precision_claim_on_many_unverified_names(self):
        sched, refs, main, _ = larger_synthetic_study()
        for reference, prediction in zip(refs, main):
            if reference["named_positive"]:
                reference["actor_set_complete"] = False
                prediction["named_challengers"].append("unverified-actor")
        result = score(sched, refs, main)
        self.assertEqual(result["metrics"]["named_precision"]["rate"], 1)
        self.assertEqual(result["evidence"]["assessable_emitted_names"], 180)
        self.assertEqual(result["provisional_screens"]["named_precision"]["status"], "inconclusive")
        self.assertIn("assessable_fraction_of_emitted_names", result["provisional_screens"]["named_precision"]["unmet_evidence"])

    def test_gain_from_none_handling_is_not_single_player_superiority(self):
        sched, refs, main, nearest = larger_synthetic_study()
        result = compare(sched, refs, {"main": main, "nearest": nearest}, bootstrap_samples=200, seed=31)
        pair = result["comparisons"][0]
        exact = pair["paired_metrics"]["exact_set"]
        self.assertEqual(exact["difference_a_minus_b"], 0.25)
        self.assertEqual(exact["paired_events"], {"a_only": 60, "b_only": 0, "both": 180, "neither": 0})
        self.assertEqual(pair["paired_metrics"]["named_recall"]["difference_a_minus_b"], 0)
        self.assertEqual(pair["paired_metrics"]["singleton_sole_person"]["difference_a_minus_b"], 0)
        self.assertEqual(pair["proposed_overall_task_benefit_screen"]["status"], "meets_proposed_screen")
        self.assertEqual(pair["proposed_stronger_single_player_screen"]["status"], "outside_proposed_screen")

    def test_controls_keep_all_shots_and_show_missing_recall_and_coverage(self):
        sched, refs, _, _ = larger_synthetic_study()
        none = [pred(s["shot_id"], s["game_id"], names=()) for s in sched]
        silent = [abstain(s["shot_id"], s["game_id"]) for s in sched]
        result = compare(sched, refs, {"always_none": none, "always_abstain": silent}, bootstrap_samples=10)
        self.assertEqual(result["methods"]["always_none"]["metrics"]["answer_coverage"]["rate"], 1)
        self.assertEqual(result["methods"]["always_none"]["metrics"]["named_recall"]["rate"], 0)
        self.assertEqual(result["methods"]["always_abstain"]["metrics"]["answer_coverage"]["rate"], 0)
        self.assertEqual(result["methods"]["always_abstain"]["metrics"]["technical_completion"]["rate"], 1)
        self.assertEqual(result["methods"]["always_none"]["metrics"]["clear_none_false_call_rate"]["rate"], 0)

    def test_missing_method_records_count_as_paired_losses_not_disappear(self):
        result = compare(scheduled(("s", "g")), [ref()], {"a": [pred()], "b": []}, bootstrap_samples=0)
        paired = result["comparisons"][0]["paired_metrics"]
        self.assertEqual(paired["exact_set"]["a"]["denominator"], 1)
        self.assertEqual(paired["exact_set"]["paired_events"]["a_only"], 1)
        self.assertEqual(paired["named_recall"]["difference_a_minus_b"], 1)
        self.assertEqual(result["comparisons"][0]["answer_availability"]["all_scheduled"],
                         {"both_answered": 0, "a_only_answered": 1, "b_only_answered": 0, "neither_answered": 0})

    def test_singleton_both_named_subset_is_secondary_not_denominator_filter(self):
        sched = scheduled(("s1", "g"), ("s2", "g"))
        refs = [ref("s1"), ref("s2")]
        main = [pred("s1"), pred("s2")]
        baseline = [pred("s1", names=("B",)), abstain("s2")]
        metric = compare(sched, refs, {"a": main, "b": baseline}, bootstrap_samples=0)["comparisons"][0]["paired_metrics"]["singleton_sole_person"]
        self.assertEqual(metric["a"]["denominator"], 2)
        self.assertEqual(metric["both_named_subset"], {"shots": 1, "a_correct_sole_person": 1, "b_correct_sole_person": 0})

    def test_game_bootstrap_keeps_perfectly_correlated_shots_together(self):
        def fixture(repeats):
            sched, refs, a, b = [], [], [], []
            for game in ("g1", "g2"):
                for index in range(repeats):
                    shot = f"{game}-{index}"
                    sched.append({"shot_id": shot, "game_id": game})
                    refs.append(ref(shot, game))
                    a.append(pred(shot, game) if game == "g1" else abstain(shot, game))
                    b.append(abstain(shot, game) if game == "g1" else pred(shot, game))
            return compare(sched, refs, {"a": a, "b": b}, bootstrap_samples=500, seed=47)["comparisons"][0]["paired_metrics"]["exact_set"]
        one, twenty = fixture(1), fixture(20)
        self.assertEqual(one["game_cluster_bootstrap"]["interval_95"], [-1, 1])
        self.assertEqual(one["game_cluster_bootstrap"], twenty["game_cluster_bootstrap"])
        self.assertEqual(one["leave_one_game_out"], {"g1": -1, "g2": 1})
        self.assertEqual(one["leave_one_game_out"], twenty["leave_one_game_out"])

    def test_zero_denominator_and_single_game_uncertainty_is_explicit(self):
        result = compare(scheduled(("s", "g")), [], {"a": [pred()], "b": []}, bootstrap_samples=20)
        metric = result["comparisons"][0]["paired_metrics"]["exact_set"]
        self.assertIsNone(metric["difference_a_minus_b"])
        self.assertIsNone(metric["game_cluster_bootstrap"]["interval_95"])
        self.assertEqual(metric["leave_one_game_out"], {"g": None})
        self.assertEqual(result["comparisons"][0]["proposed_overall_task_benefit_screen"]["status"], "inconclusive")

    def test_comparison_json_and_seed_are_reproducible(self):
        sched, refs, main, nearest = larger_synthetic_study()
        first = compare(sched, refs, {"a": main, "b": nearest}, bootstrap_samples=25, seed=3)
        second = compare(sched, refs, {"a": main, "b": nearest}, bootstrap_samples=25, seed=3)
        self.assertEqual(first, second)
        json.dumps(first, allow_nan=False)

    def test_comparison_argument_validation(self):
        for options in ({"bootstrap_samples": -1}, {"bootstrap_samples": 1.5}, {"seed": True}):
            with self.subTest(options=options):
                with self.assertRaises(ValueError):
                    compare([], [], {"a": [], "b": []}, **options)
        with self.assertRaises(ValueError):
            compare([], [], {"only_one": []})


if __name__ == "__main__":
    unittest.main()
