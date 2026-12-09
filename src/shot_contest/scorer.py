"""Pure, standard-library scoring for the proposed first shot-contest study.

No files, models, footage or reference acceptance are accessed here. Inputs are
already normalized records on one common millisecond timeline. An accepted
reference is an input assertion, not a scientific truth certified by this module.
All thresholds below are provisional discussion screens, never deployment gates.
"""

from collections import Counter
from itertools import combinations
import math
import random


SCORER_VERSION = "shot_contest_scorer_v0_1"
TIMING_WIDTH_MS = 100.0
TARGETS = {
    "named_precision": ("min", 0.95),
    "named_recall": ("min", 0.70),
    "clear_none_false_call_rate": ("max", 0.05),
    "answer_coverage": ("min", 0.60),
    "technical_completion": ("min", 0.95),
    "timing_compatibility": ("min", 0.80),
    "joint_timing_named_recall": ("min", 0.60),
}


def _ratio(numerator, denominator):
    return numerator / denominator if denominator else None


def _metric(numerator, denominator):
    return {"numerator": numerator, "denominator": denominator,
            "rate": _ratio(numerator, denominator)}


def _identity(record, context):
    if not isinstance(record, dict):
        raise ValueError(f"{context}: expected a record object")
    for field in ("shot_id", "game_id"):
        if not isinstance(record.get(field), str) or not record[field].strip():
            raise ValueError(f"{context}: {field} must be a nonempty string")
    return record["shot_id"], record["game_id"]


def _boolean(record, field, context):
    if type(record.get(field)) is not bool:
        raise ValueError(f"{context}: {field} must be a boolean")


def _names(record, field, context):
    value = record.get(field)
    if not isinstance(value, list) or any(
        not isinstance(name, str) or not name.strip() for name in value
    ):
        raise ValueError(f"{context}: {field} must be a list of nonempty IDs")
    if len(value) != len(set(value)):
        raise ValueError(f"{context}: duplicate IDs in {field}")
    return set(value)


def _interval(record, context):
    if "release_ms" not in record:
        raise ValueError(f"{context}: missing release_ms")
    value = record["release_ms"]
    if value is None:
        return
    if not isinstance(value, list) or len(value) != 2 or any(
        type(x) not in (int, float) or not math.isfinite(x) for x in value
    ) or value[0] > value[1]:
        raise ValueError(f"{context}: release_ms must be null or finite ordered [start, end]")


def _validate_reference(record):
    context = f"reference {record['shot_id']}"
    for field in ("accepted", "actor_set_complete", "anonymous_positive"):
        _boolean(record, field, context)
    positive = _names(record, "named_positive", context)
    excluded = _names(record, "named_excluded", context)
    if positive & excluded:
        raise ValueError(f"{context}: a name cannot be both positive and excluded")
    action = record.get("action")
    if action not in ("positive", "negative", "unknown"):
        raise ValueError(f"{context}: invalid action")
    has_positive = bool(positive) or record["anonymous_positive"]
    if (action == "positive") != has_positive:
        raise ValueError(f"{context}: positive action and positive actors must agree")
    if action == "unknown" and record["actor_set_complete"]:
        raise ValueError(f"{context}: unknown action cannot have a complete actor set")
    _interval(record, context)


def _validate_prediction(record):
    context = f"prediction {record['shot_id']}"
    for field in ("unnamed_challenge", "set_complete"):
        _boolean(record, field, context)
    named = _names(record, "named_challengers", context)
    status, answer = record.get("status"), record.get("answer")
    if status not in ("complete", "technical_failure", "missing_input"):
        raise ValueError(f"{context}: invalid status")
    if answer not in ("challenge", "none", "abstain"):
        raise ValueError(f"{context}: invalid answer")
    has_positive = bool(named) or record["unnamed_challenge"]
    if answer == "challenge" and not has_positive:
        raise ValueError(f"{context}: challenge requires a named or unnamed actor")
    if answer != "challenge" and has_positive:
        raise ValueError(f"{context}: none/abstain cannot contain positive actors")
    if answer == "none" and not record["set_complete"]:
        raise ValueError(f"{context}: clear-none must assert a complete set")
    if answer == "abstain" and record["set_complete"]:
        raise ValueError(f"{context}: abstain cannot assert a complete set")
    _interval(record, context)
    if status != "complete" and (answer != "abstain" or record["release_ms"] is not None):
        raise ValueError(f"{context}: failed/missing-input records must abstain with null release")


def _schedule_index(scheduled):
    if not isinstance(scheduled, list):
        raise ValueError("scheduled must be a list")
    index = {}
    for record in scheduled:
        shot_id, game_id = _identity(record, "scheduled")
        if shot_id in index:
            raise ValueError(f"duplicate scheduled shot_id: {shot_id}")
        index[shot_id] = game_id
    return index


def _records_index(records, scheduled, kind, validator):
    if not isinstance(records, list):
        raise ValueError(f"{kind} must be a list")
    index = {}
    for record in records:
        shot_id, game_id = _identity(record, kind)
        if shot_id in index:
            raise ValueError(f"duplicate {kind} shot_id: {shot_id}")
        if shot_id not in scheduled:
            raise ValueError(f"extra {kind} shot_id: {shot_id}")
        if scheduled[shot_id] != game_id:
            raise ValueError(f"{kind} game_id mismatch for {shot_id}")
        validator(record)
        index[shot_id] = record
    return index


def _timing(reference, prediction):
    result = {"reference_narrow": False, "compatible": False, "gap_ms": None,
              "reference_width_ms": None, "prediction_width_ms": None}
    if prediction is not None and prediction["status"] == "complete" and prediction["release_ms"] is not None:
        result["prediction_width_ms"] = prediction["release_ms"][1] - prediction["release_ms"][0]
    if reference is None or not reference["accepted"]:
        result["category"] = "reference_unverified"
        return result
    interval = reference["release_ms"]
    if interval is None:
        result["category"] = "reference_missing"
        return result
    width = interval[1] - interval[0]
    result["reference_width_ms"] = width
    if width == 0 or width > TIMING_WIDTH_MS:
        result["category"] = "reference_point" if width == 0 else "reference_wide"
        return result
    result["reference_narrow"] = True
    if prediction is None or prediction["status"] != "complete" or prediction["release_ms"] is None:
        result["category"] = "prediction_unavailable"
        return result
    predicted = prediction["release_ms"]
    pred_width = predicted[1] - predicted[0]
    result["prediction_width_ms"] = pred_width
    result["gap_ms"] = max(interval[0] - predicted[1], predicted[0] - interval[1], 0)
    if pred_width == 0 or pred_width > TIMING_WIDTH_MS:
        result["category"] = "prediction_point" if pred_width == 0 else "prediction_wide"
    elif max(interval[0], predicted[0]) < min(interval[1], predicted[1]):
        result["compatible"] = True
        result["category"] = "compatible"
    elif predicted[1] < interval[0]:
        result["category"] = "definitely_early"
    elif predicted[0] > interval[1]:
        result["category"] = "definitely_late"
    else:
        result["category"] = "endpoint_touch_only"
    return result


def _evaluate(shot_id, game_id, reference, prediction):
    accepted = reference is not None and reference["accepted"]
    completed = prediction is not None and prediction["status"] == "complete"
    positive = set(reference["named_positive"]) if accepted else set()
    excluded = set(reference["named_excluded"]) if accepted else set()
    ref_positive = bool(accepted and reference["action"] == "positive")
    clear_none = bool(accepted and reference["action"] == "negative" and reference["actor_set_complete"])
    full_named_set = bool(accepted and reference["actor_set_complete"]
                          and not reference["anonymous_positive"]
                          and reference["action"] in ("positive", "negative"))
    named = set(prediction["named_challengers"]) if completed else set()
    supported = named & positive
    contradicted = named - positive if full_named_set else named & excluded
    unverified = named - supported - contradicted
    missed = positive - named
    action_call = bool(completed and prediction["answer"] == "challenge")
    none_call = bool(completed and prediction["answer"] == "none")
    unnamed_call = bool(completed and prediction["unnamed_challenge"])
    exact = bool(full_named_set and completed and prediction["set_complete"]
                 and not unnamed_call and named == positive
                 and (none_call if clear_none else action_call))
    timing = _timing(reference, prediction)
    return {
        "shot_id": shot_id, "game_id": game_id,
        "status": prediction["status"] if prediction is not None else "missing_prediction",
        "reference_status": "missing" if reference is None else "accepted" if accepted else "unaccepted",
        "reference_positive": ref_positive, "reference_clear_none": clear_none,
        "reference_action_known": ref_positive or clear_none,
        "reference_anonymous_positive": bool(accepted and reference["anonymous_positive"]),
        "full_actor_set_assessable": full_named_set,
        "singleton_reference": full_named_set and len(positive) == 1,
        "multiple_reference": full_named_set and len(positive) > 1,
        "named_positive": sorted(positive), "predicted_names": sorted(named),
        "supported_names": sorted(supported), "contradicted_names": sorted(contradicted),
        "unverified_names": sorted(unverified), "missed_names": sorted(missed),
        "action_call": action_call, "none_call": none_call,
        "unnamed_call": unnamed_call,
        "abstention": bool(completed and prediction["answer"] == "abstain"),
        "partial_answer": bool(action_call and not prediction["set_complete"]),
        "answer_covered": bool(completed and (named or none_call)),
        "exact_set_correct": exact,
        "wrong_player_substitution": bool(contradicted and missed),
        "additional_wrong_name": bool(contradicted and supported),
        "definite_additional_unnamed_claim": bool(full_named_set and unnamed_call and positive <= named),
        "timing": timing,
        "joint_exact_set_correct": exact and timing["compatible"],
    }


def _evidence(rows, counts):
    games = lambda predicate: len({r["game_id"] for r in rows if predicate(r)})
    return {
        "scheduled_games": games(lambda r: True),
        "named_reference_person_shots": counts["named_reference_person_shots"],
        "named_reference_games": games(lambda r: r["named_positive"]),
        "assessable_emitted_names": counts["supported_names"] + counts["contradicted_names"],
        "assessable_fraction_of_emitted_names": _ratio(counts["supported_names"] + counts["contradicted_names"], counts["emitted_names"]),
        "complete_clear_none_shots": counts["clear_none_reference_shots"],
        "complete_clear_none_games": games(lambda r: r["reference_clear_none"]),
        "narrow_timing_references": counts["narrow_timing_reference_shots"],
        "narrow_timing_games": games(lambda r: r["timing"]["reference_narrow"]),
        "narrow_timing_named_person_shots": counts["narrow_timing_named_person_shots"],
        "narrow_timing_named_games": games(lambda r: r["timing"]["reference_narrow"] and r["named_positive"]),
        "fully_assessable_actor_set_shots": counts["fully_assessable_actor_set_shots"],
        "fully_assessable_actor_set_games": games(lambda r: r["full_actor_set_assessable"]),
        "exactly_one_challenger_shots": counts["singleton_reference_shots"],
        "exactly_one_challenger_games": games(lambda r: r["singleton_reference"]),
    }


def _screens(metrics, evidence):
    requirements = {
        "named_precision": {"assessable_emitted_names": 100, "assessable_fraction_of_emitted_names": 0.90},
        "named_recall": {"named_reference_person_shots": 100, "named_reference_games": 6},
        "clear_none_false_call_rate": {"complete_clear_none_shots": 30, "complete_clear_none_games": 5},
        "answer_coverage": {}, "technical_completion": {},
        "timing_compatibility": {"narrow_timing_references": 100, "narrow_timing_games": 6},
        "joint_timing_named_recall": {"narrow_timing_named_person_shots": 80, "narrow_timing_named_games": 6},
    }
    screens = {}
    for key, (direction, target) in TARGETS.items():
        unmet = [name for name, minimum in requirements[key].items()
                 if evidence[name] is None or evidence[name] < minimum]
        rate = metrics[key]["rate"]
        if rate is None:
            unmet.append("nonzero_denominator")
        passes = rate is not None and (rate >= target if direction == "min" else rate <= target)
        screens[key] = {"direction": direction, "target": target,
                        "minimum_evidence": requirements[key], "unmet_evidence": unmet,
                        "status": "inconclusive" if unmet else "meets_proposed_screen" if passes else "outside_proposed_screen"}
    return screens


def _summarize(rows):
    counts = {
        "scheduled_shots": len(rows),
        "technical_complete_shots": sum(r["status"] == "complete" for r in rows),
        "missing_prediction_shots": sum(r["status"] == "missing_prediction" for r in rows),
        "technical_failure_shots": sum(r["status"] == "technical_failure" for r in rows),
        "missing_input_shots": sum(r["status"] == "missing_input" for r in rows),
        "missing_reference_shots": sum(r["reference_status"] == "missing" for r in rows),
        "unaccepted_reference_shots": sum(r["reference_status"] == "unaccepted" for r in rows),
        "reference_action_known_shots": sum(r["reference_action_known"] for r in rows),
        "positive_reference_shots": sum(r["reference_positive"] for r in rows),
        "clear_none_reference_shots": sum(r["reference_clear_none"] for r in rows),
        "fully_assessable_actor_set_shots": sum(r["full_actor_set_assessable"] for r in rows),
        "singleton_reference_shots": sum(r["singleton_reference"] for r in rows),
        "multiple_reference_shots": sum(r["multiple_reference"] for r in rows),
        "anonymous_reference_positive_shots": sum(r["reference_anonymous_positive"] for r in rows),
        "named_reference_person_shots": sum(len(r["named_positive"]) for r in rows),
        "emitted_names": sum(len(r["predicted_names"]) for r in rows),
        "supported_names": sum(len(r["supported_names"]) for r in rows),
        "contradicted_names": sum(len(r["contradicted_names"]) for r in rows),
        "unverified_names": sum(len(r["unverified_names"]) for r in rows),
        "missed_names": sum(len(r["missed_names"]) for r in rows),
        "wrong_name_shots": sum(bool(r["contradicted_names"]) for r in rows),
        "wrong_player_substitution_shots": sum(r["wrong_player_substitution"] for r in rows),
        "additional_wrong_name_shots": sum(r["additional_wrong_name"] for r in rows),
        "definite_additional_unnamed_claim_shots": sum(r["definite_additional_unnamed_claim"] for r in rows),
        "positive_action_call_shots": sum(r["action_call"] for r in rows),
        "positive_action_calls_on_reference_positive": sum(r["action_call"] and r["reference_positive"] for r in rows),
        "positive_action_unrecovered_shots": sum(r["reference_positive"] and not r["action_call"] for r in rows),
        "explicit_false_none_shots": sum(r["none_call"] and r["reference_positive"] for r in rows),
        "abstained_reference_positive_shots": sum(r["abstention"] and r["reference_positive"] for r in rows),
        "failed_reference_positive_shots": sum(r["status"] != "complete" and r["reference_positive"] for r in rows),
        "named_misses_with_positive_action_call": sum(len(r["missed_names"]) for r in rows if r["action_call"]),
        "named_misses_without_positive_action_call": sum(len(r["missed_names"]) for r in rows if not r["action_call"]),
        "false_challenge_calls_on_clear_none": sum(r["action_call"] and r["reference_clear_none"] for r in rows),
        "unnamed_challenge_call_shots": sum(r["unnamed_call"] for r in rows),
        "unnamed_calls_on_reference_positive": sum(r["unnamed_call"] and r["reference_positive"] for r in rows),
        "abstention_shots": sum(r["abstention"] for r in rows),
        "partial_answer_shots": sum(r["partial_answer"] for r in rows),
        "answer_covered_shots": sum(r["answer_covered"] for r in rows),
        "exact_set_correct_shots": sum(r["exact_set_correct"] for r in rows),
        "narrow_timing_reference_shots": sum(r["timing"]["reference_narrow"] for r in rows),
        "automatic_release_available_shots": sum(r["timing"]["prediction_width_ms"] is not None for r in rows),
        "automatic_release_narrow_shots": sum(r["timing"]["prediction_width_ms"] is not None and 0 < r["timing"]["prediction_width_ms"] <= TIMING_WIDTH_MS for r in rows),
        "timing_compatible_shots": sum(r["timing"]["compatible"] for r in rows),
        "narrow_timing_named_person_shots": sum(len(r["named_positive"]) for r in rows if r["timing"]["reference_narrow"]),
        "joint_timing_supported_names": sum(len(r["supported_names"]) for r in rows if r["timing"]["compatible"]),
        "joint_exact_set_correct_shots": sum(r["joint_exact_set_correct"] for r in rows),
        "gross_timing_gap_over_250ms_shots": sum(r["timing"]["gap_ms"] is not None and r["timing"]["gap_ms"] > 250 for r in rows),
    }
    n = counts["scheduled_shots"]
    metrics = {
        "named_precision": _metric(counts["supported_names"], counts["supported_names"] + counts["contradicted_names"]),
        "named_recall": _metric(counts["supported_names"], counts["named_reference_person_shots"]),
        "clear_none_false_call_rate": _metric(counts["false_challenge_calls_on_clear_none"], counts["clear_none_reference_shots"]),
        "answer_coverage": _metric(counts["answer_covered_shots"], n),
        "technical_completion": _metric(counts["technical_complete_shots"], n),
        "timing_compatibility": _metric(counts["timing_compatible_shots"], counts["narrow_timing_reference_shots"]),
        "joint_timing_named_recall": _metric(counts["joint_timing_supported_names"], counts["narrow_timing_named_person_shots"]),
        "supported_fraction_all_named": _metric(counts["supported_names"], counts["emitted_names"]),
        "unverified_name_fraction": _metric(counts["unverified_names"], counts["emitted_names"]),
        "wrong_name_shot_incidence": _metric(counts["wrong_name_shots"], n),
        "positive_action_call_recovery": _metric(counts["positive_action_calls_on_reference_positive"], counts["positive_reference_shots"]),
        "false_none_on_positive": _metric(counts["explicit_false_none_shots"], counts["positive_reference_shots"]),
        "reference_action_coverage": _metric(counts["reference_action_known_shots"], n),
        "fully_assessable_reference_coverage": _metric(counts["fully_assessable_actor_set_shots"], n),
        "exact_set_accuracy_on_assessable": _metric(counts["exact_set_correct_shots"], counts["fully_assessable_actor_set_shots"]),
        "verified_exact_set_yield": _metric(counts["exact_set_correct_shots"], n),
        "joint_verified_yield": _metric(counts["joint_exact_set_correct_shots"], n),
    }
    evidence = _evidence(rows, counts)
    return {"counts": counts, "metrics": metrics, "evidence": evidence,
            "provisional_screens": _screens(metrics, evidence),
            "timing_categories": dict(sorted(Counter(r["timing"]["category"] for r in rows).items()))}


def _report(rows):
    result = _summarize(rows)
    game_ids = sorted({r["game_id"] for r in rows})
    per_game = {game: _summarize([r for r in rows if r["game_id"] == game]) for game in game_ids}
    equal_game = {}
    for name in result["metrics"]:
        rates = [per_game[g]["metrics"][name]["rate"] for g in game_ids
                 if per_game[g]["metrics"][name]["rate"] is not None]
        equal_game[name] = {"rate": _ratio(sum(rates), len(rates)), "contributing_games": len(rates)}
    result.update({
        "scorer_version": SCORER_VERSION,
        "interpretation": "Agreement with supplied accepted references; provisional engineering screens, not established accuracy or deployment approval.",
        "reference_and_role_eligibility_verified_by_scorer": False,
        "per_game": per_game, "equal_game_weight": equal_game,
        "strata": {name: _summarize([r for r in rows if r[field]]) for name, field in (
            ("exactly_one", "singleton_reference"), ("multiple", "multiple_reference"),
            ("clear_none", "reference_clear_none"))},
        "shots": rows,
        "limitations": [
            "Unknown and unaccepted reference claims remain unverified, never silently negative.",
            "An unnamed call does not establish which anonymous reference actor was recovered.",
            "unnamed_challenge asserts at least one additional actor beyond named_challengers; if all accepted actors are already named, this extra claim is contradicted.",
            "Positive-action call recovery records a yes/no assertion, not proof of correct actor or visible action.",
            "The scorer cannot certify reference independence, visual truth, fresh-game eligibility or native-frame tolerance.",
            "A complete prediction includes its asserted full set; partial answers receive named credit but no exact-set success.",
        ],
    })
    return result


def score(scheduled, references, predictions):
    """Score canonical records, retaining all scheduled attempts and no I/O.

    Absent prediction records are technical non-completions. Absent/unaccepted
    references are unverified. Duplicate/extra shot IDs, mismatched game IDs,
    malformed intervals and internally contradictory records raise ValueError.
    The returned object is JSON serializable, with None for empty denominators.
    Inputs are not modified. See module tests for small synthetic examples.
    """
    schedule = _schedule_index(scheduled)
    ref_index = _records_index(references, schedule, "reference", _validate_reference)
    pred_index = _records_index(predictions, schedule, "prediction", _validate_prediction)
    return _report([_evaluate(shot, game, ref_index.get(shot), pred_index.get(shot))
                    for shot, game in schedule.items()])


def _percentile(values, fraction):
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    lower = math.floor(position)
    upper = math.ceil(position)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def _paired_units(a, b, kind):
    """Return binary event sets and a shared denominator for one paired shot."""
    if kind in ("named_recall", "singleton_named_recall"):
        if kind == "singleton_named_recall" and not a["singleton_reference"]:
            return set(), set(), 0
        return set(a["supported_names"]), set(b["supported_names"]), len(a["named_positive"])
    if kind == "exact_set":
        eligible, field = a["full_actor_set_assessable"], "exact_set_correct"
    elif kind == "singleton_sole_person":
        eligible, field = a["singleton_reference"], "exact_set_correct"
    elif kind == "joint_exact_set_timing":
        eligible = a["full_actor_set_assessable"] and a["timing"]["reference_narrow"]
        field = "joint_exact_set_correct"
    else:
        eligible, field = a["reference_clear_none"], "action_call"
    if not eligible:
        return set(), set(), 0
    return ({"event"} if a[field] else set()), ({"event"} if b[field] else set()), 1


def _paired_metric(a_rows, b_rows, kind, bootstrap_samples, seed):
    game_ids = sorted({r["game_id"] for r in a_rows})
    grouped = {g: {"a_numerator": 0, "b_numerator": 0, "denominator": 0} for g in game_ids}
    table = {"a_only": 0, "b_only": 0, "both": 0, "neither": 0}
    both_named = {"shots": 0, "a_correct_sole_person": 0, "b_correct_sole_person": 0}
    for a, b in zip(a_rows, b_rows):
        aa, bb, denominator = _paired_units(a, b, kind)
        group = grouped[a["game_id"]]
        group["a_numerator"] += len(aa)
        group["b_numerator"] += len(bb)
        group["denominator"] += denominator
        table["a_only"] += len(aa - bb)
        table["b_only"] += len(bb - aa)
        table["both"] += len(aa & bb)
        table["neither"] += denominator - len(aa | bb)
        if kind == "singleton_sole_person" and a["singleton_reference"] and a["predicted_names"] and b["predicted_names"]:
            both_named["shots"] += 1
            both_named["a_correct_sole_person"] += a["exact_set_correct"]
            both_named["b_correct_sole_person"] += b["exact_set_correct"]
    total_a = sum(v["a_numerator"] for v in grouped.values())
    total_b = sum(v["b_numerator"] for v in grouped.values())
    total_d = sum(v["denominator"] for v in grouped.values())
    for group in grouped.values():
        group["difference_a_minus_b"] = _ratio(group["a_numerator"] - group["b_numerator"], group["denominator"])
    differences = [v["difference_a_minus_b"] for v in grouped.values() if v["denominator"]]
    leave_one_out = {g: _ratio(total_a - total_b - v["a_numerator"] + v["b_numerator"], total_d - v["denominator"])
                     for g, v in grouped.items()}
    replicates = []
    # Draw whole games, identically for both methods. Within-game shots/persons
    # are never resampled independently. Empty-denominator draws stay explicit.
    if len(differences) >= 2 and bootstrap_samples:
        rng = random.Random(seed)
        for _ in range(bootstrap_samples):
            sampled = [grouped[game_ids[rng.randrange(len(game_ids))]] for _ in game_ids]
            d = sum(g["denominator"] for g in sampled)
            if d:
                replicates.append(sum(g["a_numerator"] - g["b_numerator"] for g in sampled) / d)
    interval = [_percentile(replicates, 0.025), _percentile(replicates, 0.975)] if replicates else None
    output = {
        "a": _metric(total_a, total_d), "b": _metric(total_b, total_d),
        "difference_a_minus_b": _ratio(total_a - total_b, total_d),
        "equal_game_difference_a_minus_b": _ratio(sum(differences), len(differences)),
        "contributing_games": len(differences), "paired_events": table,
        "per_game": grouped, "leave_one_game_out": leave_one_out,
        "game_cluster_bootstrap": {
            "interval_95": interval, "iterations_requested": bootstrap_samples,
            "iterations_with_denominator": len(replicates), "seed": seed,
            "resampling_unit": "whole scheduled game, paired across methods",
            "scheduled_game_count": len(game_ids), "exploratory": True,
            "limitation": "Few games can give unstable or degenerate intervals; this is not a rare-error guarantee.",
        },
    }
    if kind == "singleton_sole_person":
        output["both_named_subset"] = both_named
    return output


def _comparison_screen(metrics, stronger=False):
    key = "singleton_sole_person" if stronger else "exact_set"
    target, minimum = (0.05, 80) if stronger else (0.10, 150)
    result = metrics[key]
    missing = []
    if result["a"]["denominator"] < minimum:
        missing.append(f"{minimum} assessable {'singleton' if stronger else 'complete-set'} shots")
    if result["contributing_games"] < 6:
        missing.append("six contributing games")
    safeguards = {}
    if not stronger:
        for metric in ("named_recall", "singleton_named_recall"):
            delta = metrics[metric]["difference_a_minus_b"]
            safeguards[metric] = {"difference_a_minus_b": delta, "minimum": -0.05,
                                  "meets_point_safeguard": delta is not None and delta >= -0.05}
            if delta is None:
                missing.append(f"nonzero {metric} denominator")
        if metrics["named_recall"]["a"]["denominator"] < 100 or metrics["named_recall"]["contributing_games"] < 6:
            missing.append("100 named reference challenges across six games")
    delta = result["difference_a_minus_b"]
    point_met = delta is not None and delta >= target and all(s["meets_point_safeguard"] for s in safeguards.values())
    interval = result["game_cluster_bootstrap"]["interval_95"]
    loo = list(result["leave_one_game_out"].values())
    sign_supported = bool(interval and interval[0] > 0 and loo and all(d is not None and d > 0 for d in loo))
    status = ("inconclusive" if missing else "outside_proposed_screen" if not point_met
              else "meets_proposed_screen" if sign_supported else "inconclusive")
    return {"status": status, "target_difference_min": target,
            "minimum_cases": minimum, "minimum_games": 6,
            "unmet_evidence": missing, "point_target_and_safeguards_met": point_met,
            "recall_safeguards": safeguards, "positive_sign_stable_under_cluster_checks": sign_supported,
            "interpretation": "Provisional comparative screen only; no deployment or automatic study extension."}


def _answer_availability(a_rows, b_rows):
    def count(pairs):
        table = {"both_answered": 0, "a_only_answered": 0, "b_only_answered": 0,
                 "neither_answered": 0}
        for a, b in pairs:
            key = ("both_answered" if a["answer_covered"] and b["answer_covered"]
                   else "a_only_answered" if a["answer_covered"]
                   else "b_only_answered" if b["answer_covered"] else "neither_answered")
            table[key] += 1
        return table
    pairs = list(zip(a_rows, b_rows))
    full = [(a, b) for a, b in pairs if a["full_actor_set_assessable"]]
    both = [(a, b) for a, b in full if a["answer_covered"] and b["answer_covered"]]
    return {"all_scheduled": count(pairs), "fully_assessable_reference_cases": count(full),
            "secondary_both_answered_exact_set": {
                "a": _metric(sum(a["exact_set_correct"] for a, _ in both), len(both)),
                "b": _metric(sum(b["exact_set_correct"] for _, b in both), len(both)),
            },
            "note": "An answered case has named credit or a complete none answer; this conditional subset does not replace all eligible cases in primary paired comparisons."}


def compare(scheduled, references, methods, *, bootstrap_samples=10000, seed=0):
    """Pair every named method on identical scheduled/reference cases, with no I/O.

    ``methods`` maps method names to canonical prediction lists. For each pair,
    differences mean the earlier method minus the later method in mapping order.
    Empty outputs and abstentions remain losses in reference-based denominators.
    Bootstrap games include the whole scheduled game, not independent shots.
    ``bootstrap_samples=0`` disables intervals and leaves sign checks inconclusive.
    """
    if not isinstance(methods, dict) or len(methods) < 2 or any(
        not isinstance(name, str) or not name.strip() for name in methods
    ):
        raise ValueError("methods must map at least two nonempty method names to prediction lists")
    if type(bootstrap_samples) is not int or bootstrap_samples < 0:
        raise ValueError("bootstrap_samples must be a nonnegative integer")
    if type(seed) is not int:
        raise ValueError("seed must be an integer")
    reports = {name: score(scheduled, references, predictions) for name, predictions in methods.items()}
    comparisons = []
    for a_name, b_name in combinations(methods, 2):
        a, b = reports[a_name]["shots"], reports[b_name]["shots"]
        paired = {key: _paired_metric(a, b, key, bootstrap_samples, seed) for key in (
            "exact_set", "named_recall", "singleton_named_recall", "singleton_sole_person",
            "clear_none_false_calls", "joint_exact_set_timing")}
        comparisons.append({"method_a": a_name, "method_b": b_name, "paired_metrics": paired,
                            "answer_availability": _answer_availability(a, b),
                            "proposed_overall_task_benefit_screen": _comparison_screen(paired),
                            "proposed_stronger_single_player_screen": _comparison_screen(paired, stronger=True),
                            "direction_note": "Positive a-minus-b favors A except false calls, where negative favors A."})
    return {"scorer_version": SCORER_VERSION, "methods": reports, "comparisons": comparisons,
            "interpretation": "Exploratory paired game-level comparisons against supplied accepted references; no automatic deployment decision."}
