"""Synthetic metadata/response checks only: no media, network, or model calls."""
import copy
from dataclasses import FrozenInstanceError, replace
import hashlib
import importlib
import json
from pathlib import Path
import subprocess
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from shot_contest.adapter import NativeFrame, NativeManifest, OfflineAdapter, select_coarse_frames, select_dense_frames
from shot_contest.contracts import ContractError, MissingInputError, LiveExecutionDisabled, SealedJSON, execute_live, prediction


def make_adapter(*, image_bytes=b"synthetic-only", width=200, height=100, cut_index=None):
    """Reusable offline integration fixture; no image is decoded or opened."""
    frames = tuple(NativeFrame(f"private-native-{i}", i * 100, width, height,
                               hashlib.sha256(image_bytes).hexdigest(),
                               source_ref=f"C:\\private\\frame-{i}.png", cut_before=(i == cut_index))
                   for i in range(80))
    metadata = {"period": 4, "event_clock": "03:12.4", "shooter_id": "private-player-S",
                "shooter_name": "Synthetic Shooter", "shooter_team_id": "private-team-A",
                "team_ids": ["private-team-A", "private-team-B"],
                "roster": [{"player_id": f"private-player-{p}", "name": name, "jersey": jersey,
                            "team_id": f"private-team-{team}"}
                           for p, name, jersey, team in [("S", "Synthetic Shooter", "1", "A"),
                                                         ("D", "Synthetic Defender", "2", "B"),
                                                         ("E", "Synthetic Other", "3", "B")]]}
    return OfflineAdapter("private-shot", "private-game", metadata, NativeManifest(frames, complete=True))


def prepare_dense(adapter):
    adapter.coarse_request()
    return adapter.dense_request({"decision": "located", "frame_id": "f000030", "reason": "located"})


def neutral_response():
    """Three native release frames and only two visible opposing players."""
    return {"decision": "observed", "reason": "observed",
            "release": {"last_supported_frame": "f000030", "first_free_frame": "f000032"},
            "shooter_actor_id": "S",
            "actors": [{"actor_id": a, "player_id": f"p{i:04d}", "team_id": "t00" if i == 0 else "t01",
                        "identity_status": "resolved", "identity_basis": "readable_jersey",
                        "identity_frame_ids": ["f000030"]} for i, a in enumerate("SDE")],
            "frames": [{"frame_id": f"f{i:06d}", "census_complete": True,
                        "players": [{"actor_id": a, "head_state": "usable", "head_box": box}
                                    for a, box in [("S", [490, 490, 510, 510]),
                                                   ("D", [540, 490, 560, 510]),
                                                   ("E", [690, 490, 710, 510])]]}
                       for i in range(30, 33)]}


def action_response(**changes):
    response = {"answer": "challenge", "challenger_actor_ids": ["D"],
                "evidence_frame_ids": [f"f{i:06d}" for i in range(30, 33)],
                "unnamed_challenge": False, "set_complete": True, "absence_view_sufficient": False,
                "release": {"last_supported_frame": "f000030", "first_free_frame": "f000032"},
                "reason": "supported"}
    response.update(changes)
    return response


class AdapterTests(unittest.TestCase):
    def ready(self, neutral=None, **kwargs):
        adapter = make_adapter(**kwargs)
        prepare_dense(adapter)
        adapter.action_request(neutral or neutral_response())
        return adapter

    def test_package_import_has_no_heavy_or_sdk_imports(self):
        src = str(Path(__file__).resolve().parents[1] / "src")
        code = ("import sys; sys.path.insert(0, " + repr(src) + "); import shot_contest; "
                "assert not any(x in sys.modules for x in ['torch','cv2','google.genai','requests'])")
        result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_four_hz_half_open_grid_ties_earlier(self):
        adapter = make_adapter()
        coarse = adapter.coarse_request().to_dict()
        self.assertEqual(len(coarse["frames"]), 32)
        self.assertEqual([f["timestamp_ms"] for f in coarse["frames"][:4]], [0, 200, 500, 700])
        self.assertEqual(coarse["frames"][-1]["timestamp_ms"], 7700)

    def test_dense_keeps_all_native_frames_and_clips_edges(self):
        adapter = make_adapter()
        dense = prepare_dense(adapter).to_dict()
        self.assertEqual([f["timestamp_ms"] for f in dense["frames"]], list(range(2000, 4001, 100)))
        edge = select_dense_frames(adapter.manifest, "private-native-0")
        self.assertEqual([f.timestamp_ms for f in edge], list(range(0, 1001, 100)))

    def test_manifest_rejects_missing_disordered_nonfinite_and_duplicate(self):
        original = make_adapter().manifest
        for frames, complete in [(original.frames, False), (tuple(reversed(original.frames)), True),
                                  ((original.frames[0], original.frames[0]), True)]:
            with self.subTest(complete=complete, length=len(frames)), self.assertRaises(ContractError):
                NativeManifest(frames, complete=complete)
        with self.assertRaises(ContractError):
            replace(original.frames[0], timestamp_ms=float("nan"))
        with self.assertRaises(MissingInputError):
            select_coarse_frames(NativeManifest((original.frames[0],), complete=True))

    def test_packets_hide_private_ids_paths_and_do_not_mutate_receipts(self):
        adapter = self.ready()
        packet = adapter.action_request(neutral_response())
        self.assertNotIn("private-", packet.canonical_json)
        self.assertNotIn("C:\\", packet.canonical_json)
        self.assertIn("Synthetic Shooter", packet.canonical_json)
        exported = packet.to_dict(); exported["metadata"]["shot_id"] = "changed"
        self.assertEqual(packet.to_dict()["metadata"]["shot_id"], "s0000")
        self.assertIn("private", adapter.private_frame_bindings.canonical_json)
        with self.assertRaises(FrozenInstanceError):
            packet.sha256 = "changed"
        self.assertEqual(len(adapter.receipts.to_dict()["private_input_sha256"]), 64)

    def test_unapproved_metadata_and_model_rejected(self):
        adapter = make_adapter()
        raw = adapter._input_receipt.to_dict()["metadata"]
        for key in ["score", "game_id", "source_path", "made", "reference"]:
            altered = dict(raw, **{key: "forbidden"})
            with self.subTest(key=key), self.assertRaises(ContractError):
                OfflineAdapter("shot", "game", altered, adapter.manifest)
        with self.assertRaises(ContractError):
            OfflineAdapter("shot", "game", raw, adapter.manifest, model="other-model")

    def test_response_schema_and_coarse_ownership(self):
        adapter = make_adapter(); adapter.coarse_request()
        invalid = ['{"decision":"located","decision":"abstain","frame_id":null,"reason":"missing_release"}',
                   {"decision": "located", "frame_id": "f000031", "reason": "located"},
                   {"decision": [], "frame_id": None, "reason": "missing_release"},
                   {"decision": "located", "frame_id": "f000030", "reason": "located", "score": 1}]
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(ContractError):
                adapter.dense_request(value)
        self.assertEqual(adapter.receipts.to_dict()["responses"], {})

    def test_neutral_requires_all_native_release_frames(self):
        adapter = make_adapter(); prepare_dense(adapter)
        data = neutral_response(); del data["frames"][1]
        with self.assertRaises(ContractError):
            adapter.action_request(data)

    def test_release_cannot_cross_declared_cut(self):
        adapter = make_adapter(cut_index=31); prepare_dense(adapter)
        with self.assertRaises(ContractError):
            adapter.action_request(neutral_response())

    def test_identity_basis_and_frame_provenance_required(self):
        for change in [{"identity_frame_ids": []}, {"identity_frame_ids": ["f999999"]},
                       {"identity_basis": "unknown"}, {"player_id": None}]:
            adapter = make_adapter(); prepare_dense(adapter)
            data = neutral_response(); data["actors"][1].update(change)
            with self.subTest(change=change), self.assertRaises(ContractError):
                adapter.action_request(data)
        data = neutral_response(); data["actors"][1]["identity_basis"] = "roster_elimination"
        self.assertEqual(self.ready(data).baseline_prediction()["named_challengers"], ["private-player-D"])

    def test_sealed_answers_cannot_be_overwritten(self):
        adapter = self.ready()
        original = adapter.receipts.sha256
        changed = neutral_response(); changed["actors"][1]["identity_basis"] = "appearance"
        with self.assertRaises(ContractError):
            adapter.action_request(changed)
        self.assertEqual(adapter.receipts.sha256, original)

    def test_named_multiple_and_partial_answers(self):
        result = self.ready().complete(action_response(challenger_actor_ids=["D", "E"]))
        self.assertEqual(result["named_challengers"], ["private-player-D", "private-player-E"])
        neutral = neutral_response()
        neutral["actors"][2].update(player_id=None, identity_status="unknown", identity_basis="unknown", identity_frame_ids=[])
        partial = self.ready(neutral).complete(action_response(challenger_actor_ids=["D", "E"], unnamed_challenge=True, set_complete=False, reason="supported_partial"))
        self.assertTrue(partial["unnamed_challenge"])
        self.assertFalse(partial["set_complete"])
        self.assertEqual(set(partial), {"shot_id", "game_id", "status", "answer", "named_challengers", "unnamed_challenge", "set_complete", "release_ms"})

    def test_unnamed_only_stays_unnamed(self):
        neutral = neutral_response()
        neutral["actors"][1].update(player_id=None, identity_status="unknown", identity_basis="unknown", identity_frame_ids=[])
        adapter = self.ready(neutral)
        result = adapter.complete(action_response(unnamed_challenge=True, reason="identity_unknown"))
        self.assertEqual(result["named_challengers"], [])
        self.assertEqual(result["answer"], "challenge")
        self.assertEqual(adapter.baseline_prediction()["answer"], "abstain")

    def test_none_requires_adequate_view_and_complete_empty_set(self):
        response = action_response(answer="none", challenger_actor_ids=[], absence_view_sufficient=True, reason="no_visible_challenge")
        self.assertEqual(self.ready().complete(response)["answer"], "none")
        for change in [{"set_complete": False}, {"absence_view_sufficient": False}, {"challenger_actor_ids": ["D"]}]:
            with self.subTest(change=change), self.assertRaises(ContractError):
                self.ready().complete(dict(response, **change))
        neutral = neutral_response(); neutral["frames"][1]["census_complete"] = False
        with self.assertRaises(ContractError):
            self.ready(neutral).complete(response)

    def test_action_rejects_interval_repair_and_incomplete_evidence(self):
        for change in [{"release": {"last_supported_frame": "f000031", "first_free_frame": "f000032"}},
                       {"evidence_frame_ids": ["f000030"]}, {"challenger_actor_ids": ["S"]},
                       {"challenger_actor_ids": ["D", "D"]}, {"reason": "no_visible_challenge"}]:
            with self.subTest(change=change), self.assertRaises(ContractError):
                self.ready().complete(action_response(**change))

    def test_action_requires_specific_observed_unnamed_actor(self):
        for ids in [[], ["D"]]:
            with self.subTest(ids=ids), self.assertRaises(ContractError):
                self.ready().complete(action_response(challenger_actor_ids=ids, unnamed_challenge=True))
        neutral = neutral_response()
        del neutral["frames"][1]["players"][1]
        with self.assertRaises(ContractError):
            self.ready(neutral).complete(action_response())
        neutral = neutral_response()
        for frame in neutral["frames"]:
            frame["players"][1].update(head_state="not_visible", head_box=None)
        self.assertEqual(self.ready(neutral).complete(action_response())["answer"], "challenge")

    def test_abstentions_and_failures_preserve_all_shot_record(self):
        adapter = make_adapter(); adapter.coarse_request()
        self.assertIsNone(adapter.dense_request({"decision": "abstain", "frame_id": None, "reason": "missing_release"}))
        self.assertEqual(adapter.stopped_prediction()["answer"], "abstain")
        for status in ["technical_failure", "missing_input"]:
            result = make_adapter().stopped_prediction(status=status, reason="synthetic_failure")
            self.assertEqual((result["status"], result["release_ms"], result["named_challengers"]), (status, None, []))
        result = self.ready().complete(action_response(answer="abstain", challenger_actor_ids=[], set_complete=False,
                                                    release=None, evidence_frame_ids=[], reason="upstream_conflict"))
        self.assertEqual(result["release_ms"], None)
        adapter = self.ready()
        result = adapter.complete(action_response(answer="abstain", challenger_actor_ids=[], set_complete=False,
                                                  release=None, evidence_frame_ids=[], reason="insufficient_view"))
        self.assertEqual(result["release_ms"], [3000, 3200])
        self.assertIn("sealed_neutral", adapter.diagnostics.to_dict()[-1]["release_origin"])

    def test_explicit_live_refusal(self):
        with self.assertRaises(LiveExecutionDisabled):
            execute_live(enabled=True, sender=lambda: self.fail("Must never call sender"))

    def test_baseline_stable_single_prediction_is_complete_hypothesis(self):
        result = self.ready().baseline_prediction()
        self.assertEqual(result["named_challengers"], ["private-player-D"])
        self.assertTrue(result["set_complete"])
        self.assertEqual(result["release_ms"], [3000, 3200])

    def test_baseline_uses_aspect_correct_head_distance(self):
        neutral = neutral_response()
        for frame in neutral["frames"]:
            frame["players"][1]["head_box"] = [590, 490, 610, 510]
            frame["players"][2]["head_box"] = [490, 640, 510, 660]
        self.assertEqual(self.ready(neutral).baseline_prediction()["named_challengers"], ["private-player-E"])

    def test_baseline_abstains_on_tie_switch_or_unknown_competitor(self):
        variants = []
        tie = neutral_response(); tie["frames"][0]["players"][2]["head_box"] = [440, 490, 460, 510]
        variants.append((tie, "exact_distance_tie"))
        switch = neutral_response(); switch["frames"][1]["players"][2]["head_box"] = [510, 490, 530, 510]
        variants.append((switch, "nearest_actor_switch"))
        uncertain = neutral_response(); uncertain["frames"][0]["players"][2].update(head_state="uncertain", head_box=None)
        variants.append((uncertain, "competing_head_anchor_unknown"))
        unknown = neutral_response(); unknown["actors"][2].update(player_id=None, team_id=None, identity_status="unknown", identity_basis="unknown", identity_frame_ids=[])
        variants.append((unknown, "visible_player_team_unknown"))
        for neutral, reason in variants:
            with self.subTest(reason=reason):
                result = self.ready(neutral).baseline_result().to_dict()
                self.assertEqual(result["prediction"]["answer"], "abstain")
                self.assertEqual(result["reasons"], [reason])


if __name__ == "__main__":
    unittest.main()
