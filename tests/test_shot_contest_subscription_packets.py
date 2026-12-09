"""Synthetic subscription isolation tests; no filesystem media or live models."""
from dataclasses import FrozenInstanceError, replace
import copy
import hashlib
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from shot_contest.adapter import NativeFrame, NativeManifest
from shot_contest.contracts import ContractError, SealedJSON
from shot_contest.subscription_packets import (SubscriptionWorkflow, encode_request,
                                               validate_packet)


def fixture(role="candidate", workflow_id="private-workflow", *, cut_index=None,
            metadata_change=None):
    blobs = {f"f{i:06d}": b"\x89PNG\r\n\x1a\nSYNTHETIC-NOT-DECODED-" + str(i).encode()
             for i in range(80)}
    frames = tuple(NativeFrame(f"private-native-{i}", i*100, 200, 100,
                    hashlib.sha256(blobs[f"f{i:06d}"]).hexdigest(),
                    source_ref=f"C:\\private-project\\reference-source-{i}.png", cut_before=i == cut_index)
                   for i in range(80))
    metadata = {"period": 4, "event_clock": "03:12.4", "shooter_id": "private-S",
                "shooter_name": "Synthetic Shooter", "shooter_team_id": "private-team-A",
                "team_ids": ["private-team-A", "private-team-B"],
                "roster": [{"player_id": f"private-{p}", "name": name, "jersey": jersey,
                            "team_id": f"private-team-{team}"}
                           for p, name, jersey, team in [("S", "Synthetic Shooter", "1", "A"),
                                                         ("D", "Synthetic Defender", "2", "B"),
                                                         ("E", "Synthetic Other", "3", "B")]]}
    if metadata_change:
        metadata.update(metadata_change)
    workflow = SubscriptionWorkflow(role, workflow_id, "synthetic-subscription-label",
                                    "private-shot", "private-game", metadata,
                                    NativeManifest(frames, complete=True))
    return workflow, blobs


def coarse():
    return {"decision": "located", "frame_id": "f000030", "reason": "located"}


def neutral():
    return {"decision": "observed", "reason": "observed",
            "release": {"last_supported_frame": "f000030", "first_free_frame": "f000032"},
            "shooter_actor_id": "S",
            "actors": [{"actor_id": a, "player_id": f"p{i:04d}",
                        "team_id": "t00" if i == 0 else "t01", "identity_status": "resolved",
                        "identity_basis": "readable_jersey", "identity_frame_ids": ["f000030"]}
                       for i, a in enumerate("SDE")],
            "frames": [{"frame_id": f"f{i:06d}", "census_complete": True,
                        "players": [{"actor_id": a, "head_state": "usable", "head_box": box}
                                    for a, box in [("S", [490, 490, 510, 510]),
                                                   ("D", [540, 490, 560, 510]),
                                                   ("E", [690, 490, 710, 510])]]}
                       for i in range(30, 33)]}


def action(**changes):
    value = {"answer": "challenge", "challenger_actor_ids": ["D"],
             "evidence_frame_ids": [f"f{i:06d}" for i in range(30, 33)],
             "unnamed_challenge": False, "set_complete": True,
             "absence_view_sufficient": False,
             "release": {"last_supported_frame": "f000030", "first_free_frame": "f000032"},
             "reason": "supported"}
    value.update(changes)
    return value



def source_binding(workflow, packet, answer):
    # Synthetic transport receipt only; never a live source claim.
    parsed = json.loads(answer) if isinstance(answer, str) else answer
    return {"workflow_sha256": workflow.identity.sha256, "workflow_role": workflow.role,
            "request_sha256": packet.sha256, "stage": packet.stage,
            "answer_sha256": SealedJSON.seal(parsed).sha256}


def _bind(workflow, packet, answer):
    return workflow.bind_response(packet, answer, source_binding=source_binding(workflow, packet, answer))


def to_dense(workflow):
    packet = workflow.coarse_request()
    return workflow.dense_request(_bind(workflow, packet, coarse()))


def to_action(workflow, value=None):
    packet = to_dense(workflow)
    return workflow.action_request(_bind(workflow, packet, neutral() if value is None else value))


def images(packet, blobs):
    return {frame["frame_id"]: blobs[frame["frame_id"]]
            for frame in packet.public_payload.to_dict()["frames"]}


class SubscriptionPacketsTests(unittest.TestCase):
    def test_serialization_is_offline_allowlisted_and_hides_private_identifiers(self):
        with patch("builtins.open", side_effect=AssertionError("No path reads permitted")):
            workflow, blobs = fixture()
            packet = workflow.coarse_request()
            encoded = encode_request(packet, images(packet, blobs))
        text = encoded.prompt_text
        for forbidden in ("private-", "private-workflow", "private-shot", "private-game", "C:\\",
                          "source_ref", "native_id", "shot_id", "game_id", "gemini-4-carbon"):
            self.assertNotIn(forbidden, text)
        self.assertIn("Synthetic Shooter", text)
        self.assertEqual(len(encoded.attachments), 32)
        self.assertFalse(encoded.private_receipt.to_dict()["sent"])
        self.assertTrue(workflow.identity.to_dict()["evaluation_identity"].startswith("subscription_candidate_v0_1/"))

    def test_extra_input_metadata_and_reference_outcomes_are_rejected(self):
        for field in ("reference", "candidate_prediction", "accepted", "made", "source_path"):
            with self.subTest(field=field), self.assertRaises(ContractError):
                fixture(metadata_change={field: "forbidden"})

    def test_only_issued_packets_and_exact_public_fields_can_serialize(self):
        workflow, blobs = fixture()
        packet = workflow.coarse_request()
        changed = packet.public_payload.to_dict()
        changed["candidate_results"] = {"answer": "none"}
        forged = replace(packet, public_payload=SealedJSON.seal(changed))
        for value in (changed, forged):
            with self.assertRaises(ContractError):
                encode_request(value, images(packet, blobs))
        with self.assertRaises(FrozenInstanceError):
            packet.stage = "action"

    def test_changed_issued_provenance_is_detected(self):
        workflow, _ = fixture()
        packet = workflow.coarse_request()
        old = packet.provenance
        # Simulate a corrupted in-memory receipt; no normal API mutates a packet.
        object.__setattr__(packet, "provenance", SealedJSON.seal({"workflow_sha256": "0"*64}))
        with self.assertRaises(ContractError):
            validate_packet(packet)
        object.__setattr__(packet, "provenance", old)
        validate_packet(packet)

    def test_changed_owned_observations_are_rejected(self):
        workflow, _ = fixture()
        packet = to_action(workflow)
        old = packet.public_payload
        value = old.to_dict()
        value["own_observations"]["actors"][1]["identity_basis"] = "appearance"
        object.__setattr__(packet, "public_payload", SealedJSON.seal(value))
        with self.assertRaises(ContractError):
            validate_packet(packet)
        object.__setattr__(packet, "public_payload", old)

    def test_images_are_hash_bound_ordered_and_never_silently_dropped(self):
        workflow, blobs = fixture()
        packet = workflow.coarse_request()
        original = images(packet, blobs)
        encoded = encode_request(packet, dict(reversed(list(original.items()))))
        self.assertEqual([a.frame_id for a in encoded.attachments], list(original))
        for changed in (dict(list(original.items())[1:]), dict(original, unexpected=b"x"),
                        {**original, next(iter(original)): b"changed"}):
            with self.assertRaises(ContractError):
                encode_request(packet, changed)

    def test_correct_hash_with_wrong_mime_signature_rejected_without_decode(self):
        workflow, _ = fixture()
        manifest = workflow._adapter.manifest
        wrong = b"not-an-image"
        bad_manifest = NativeManifest(tuple(replace(f, sha256=hashlib.sha256(wrong).hexdigest())
                                            for f in manifest.frames), complete=True)
        metadata = workflow._adapter._input_receipt.to_dict()["metadata"]
        other = SubscriptionWorkflow("candidate", "different", "synthetic", "shot", "game", metadata, bad_manifest)
        packet = other.coarse_request()
        with self.assertRaises(ContractError):
            encode_request(packet, {f["frame_id"]: wrong for f in packet.public_payload.to_dict()["frames"]})

    def test_mixed_candidate_and_two_reference_responses_rejected(self):
        workflows = [fixture(role)[0] for role in ("candidate", "reference_a", "reference_b")]
        replies = [_bind(w, w.coarse_request(), coarse()) for w in workflows]
        for i,w in enumerate(workflows):
            for j,reply in enumerate(replies):
                if i != j:
                    with self.subTest(target=i, source=j), self.assertRaises(ContractError):
                        w.dense_request(reply)

    def test_same_declared_identity_does_not_authorize_another_instance_response(self):
        first, _ = fixture("reference_a")
        second, _ = fixture("reference_a")
        self.assertEqual(first.identity, second.identity)
        response = _bind(first, first.coarse_request(), coarse())
        second.coarse_request()
        with self.assertRaises(ContractError):
            second.dense_request(response)

    def test_reference_cannot_consume_candidate_neutral_or_raw_results(self):
        candidate, _ = fixture()
        reference, _ = fixture("reference_a")
        cpacket = to_dense(candidate)
        rpacket = to_dense(reference)
        foreign = _bind(candidate, cpacket, neutral())
        for value in (foreign, neutral(), {"candidate": {"answer": "none"}}):
            with self.assertRaises(ContractError):
                reference.action_request(value)
        valid = _bind(reference, rpacket, neutral())
        reference.action_request(valid)

    def test_response_must_belong_to_exact_request_and_stage(self):
        workflow, _ = fixture()
        coarse_packet = workflow.coarse_request()
        reply = _bind(workflow, coarse_packet, coarse())
        forged = replace(reply, stage="neutral")
        with self.assertRaises(ContractError):
            workflow.action_request(forged)
        with self.assertRaises(ContractError):
            workflow.action_request(reply)

    def test_transport_source_binding_required_and_foreign_role_rejected(self):
        candidate, _ = fixture()
        reference, _ = fixture("reference_a")
        cp = candidate.coarse_request()
        rp = reference.coarse_request()
        with self.assertRaises(TypeError):
            reference.bind_response(rp, coarse())
        with self.assertRaises(ContractError):
            reference.bind_response(rp, coarse(), source_binding=source_binding(candidate, cp, coarse()))
        self.assertEqual(reference.receipts.to_dict()["responses"], {})

    def test_transport_binding_answer_hash_and_extra_fields_fail_closed(self):
        workflow, _ = fixture()
        packet = workflow.coarse_request()
        valid = source_binding(workflow, packet, coarse())
        for binding in (dict(valid, answer_sha256="0"*64),
                        dict(valid, candidate_result={"answer":"none"}),
                        dict(valid, stage="neutral")):
            with self.assertRaises(ContractError):
                workflow.bind_response(packet, coarse(), source_binding=binding)
        self.assertEqual(workflow.receipts.to_dict()["responses"], {})

    def test_valid_source_binding_is_sealed_against_caller_mutation(self):
        workflow, _ = fixture()
        packet = workflow.coarse_request()
        binding = source_binding(workflow, packet, coarse())
        response = workflow.bind_response(packet, coarse(), source_binding=binding)
        binding["workflow_role"] = "reference_b"
        self.assertEqual(response.provenance.to_dict()["source_binding"]["workflow_role"], "candidate")
        workflow.dense_request(response)

    def test_answered_and_previous_stage_packets_cannot_be_sent_again(self):
        workflow, blobs = fixture()
        coarse_packet = workflow.coarse_request()
        reply = _bind(workflow, coarse_packet, coarse())
        with self.assertRaises(ContractError):
            encode_request(coarse_packet, images(coarse_packet, blobs))
        dense_packet = workflow.dense_request(reply)
        workflow.action_request(_bind(workflow, dense_packet, neutral()))
        with self.assertRaises(ContractError):
            encode_request(dense_packet, images(dense_packet, blobs))

    def test_identical_response_replay_is_idempotent_but_changed_answer_rejected(self):
        workflow, _ = fixture()
        packet = workflow.coarse_request()
        response = _bind(workflow, packet, coarse())
        self.assertIs(response, _bind(workflow, packet, json.dumps(coarse())))
        changed = coarse(); changed["frame_id"] = "f000035"
        with self.assertRaises(ContractError):
            _bind(workflow, packet, changed)

    def test_semantic_invalid_response_does_not_bind_or_advance(self):
        workflow, _ = fixture()
        packet = workflow.coarse_request()
        bad = coarse(); bad["frame_id"] = "f000031"  # Not in the4Hz nomination set.
        with self.assertRaises(ContractError):
            _bind(workflow, packet, bad)
        self.assertEqual(workflow.receipts.to_dict()["responses"], {})
        validate_packet(packet)

    def test_arbitrary_response_fields_and_duplicate_json_keys_rejected(self):
        workflow, _ = fixture()
        packet = workflow.coarse_request()
        for value in ({**coarse(), "reference_answer": "none"},
                      '{"decision":"located","decision":"abstain","frame_id":null,"reason":"missing_release"}'):
            with self.assertRaises(ContractError):
                _bind(workflow, packet, value)

    def test_candidate_preserves_normalized_result_and_existing_baseline(self):
        workflow, _ = fixture()
        packet = to_action(workflow)
        response = _bind(workflow, packet, action())
        result = workflow.finish(response)
        self.assertEqual(result["kind"], "candidate_prediction")
        self.assertEqual(result["prediction"]["named_challengers"], ["private-D"])
        self.assertEqual(workflow.baseline_prediction()["named_challengers"], ["private-D"])
        self.assertEqual(workflow.finish(response), result)
        with self.assertRaises(ContractError):
            validate_packet(packet)

    def test_both_reference_roles_remain_unaccepted_proposals(self):
        for role in ("reference_a", "reference_b"):
            workflow, _ = fixture(role)
            packet = to_action(workflow)
            result = workflow.finish(_bind(workflow, packet, action()))
            self.assertEqual(result["kind"], "reference_proposal")
            self.assertFalse(result["accepted"])
            self.assertFalse(result["reference_protocol_accepted"])
            with self.assertRaises(ContractError):
                workflow.baseline_prediction()

    def test_multiple_named_challengers_and_partial_extra_actor_preserved(self):
        workflow, _ = fixture()
        packet = to_action(workflow)
        result = workflow.finish(_bind(workflow, packet, action(challenger_actor_ids=["D", "E"])))
        self.assertEqual(result["prediction"]["named_challengers"], ["private-D", "private-E"])
        reference, _ = fixture("reference_a")
        n = neutral()
        n["actors"][2].update(player_id=None, identity_status="unknown", identity_basis="unknown", identity_frame_ids=[])
        packet = to_action(reference, n)
        result = reference.finish(_bind(reference, packet, action(challenger_actor_ids=["D", "E"],
                                  unnamed_challenge=True, set_complete=False, reason="supported_partial")))
        self.assertEqual(result["prediction"]["named_challengers"], ["private-D"])
        self.assertTrue(result["prediction"]["unnamed_challenge"])
        self.assertFalse(result["prediction"]["set_complete"])

    def test_no_visible_requires_complete_empty_and_sufficient_view(self):
        workflow, _ = fixture("reference_b")
        packet = to_action(workflow)
        no = action(answer="none", challenger_actor_ids=[], absence_view_sufficient=True,
                    reason="no_visible_challenge")
        for bad in (dict(no, absence_view_sufficient=False), dict(no, set_complete=False)):
            with self.assertRaises(ContractError):
                _bind(workflow, packet, bad)
        result = workflow.finish(_bind(workflow, packet, no))
        self.assertEqual(result["prediction"]["answer"], "none")
        self.assertEqual(result["prediction"]["named_challengers"], [])
        self.assertFalse(result["accepted"])

    def test_incomplete_visible_census_cannot_become_clear_none(self):
        workflow, _ = fixture("reference_a")
        n = neutral(); n["frames"][1]["census_complete"] = False
        packet = to_action(workflow, n)
        with self.assertRaises(ContractError):
            _bind(workflow, packet, action(answer="none", challenger_actor_ids=[],
                absence_view_sufficient=True, reason="no_visible_challenge"))

    def test_phantom_unnamed_and_changed_release_rejected(self):
        workflow, _ = fixture()
        packet = to_action(workflow)
        for bad in (action(unnamed_challenge=True),
                    action(release={"last_supported_frame":"f000031", "first_free_frame":"f000032"})):
            with self.assertRaises(ContractError):
                _bind(workflow, packet, bad)

    def test_ordinary_action_abstention_retains_own_neutral_timing(self):
        workflow, _ = fixture("reference_a")
        packet = to_action(workflow)
        value = action(answer="abstain", challenger_actor_ids=[], evidence_frame_ids=[],
                       set_complete=False, release=None, reason="insufficient_view")
        result = workflow.finish(_bind(workflow, packet, value))
        self.assertEqual(result["prediction"]["status"], "complete")
        self.assertEqual(result["prediction"]["answer"], "abstain")
        self.assertEqual(result["prediction"]["release_ms"], [3000, 3200])

    def test_coarse_and_neutral_abstentions_finish_without_action(self):
        for stage in ("coarse", "neutral"):
            workflow, _ = fixture("reference_b")
            if stage == "coarse":
                packet = workflow.coarse_request()
                answer = {"decision":"abstain", "frame_id":None, "reason":"missing_release"}
                response = _bind(workflow, packet, answer)
                result = workflow.dense_request(response)
                first_result = workflow.result()
                self.assertIsNone(workflow.dense_request(response))
            else:
                packet = to_dense(workflow)
                answer = {"decision":"abstain", "reason":"timing_unknown", "release":None,
                          "shooter_actor_id":None, "actors":[], "frames":[]}
                response = _bind(workflow, packet, answer)
                result = workflow.action_request(response)
                first_result = workflow.result()
                self.assertIsNone(workflow.action_request(response))
            self.assertIsNone(result)
            self.assertEqual(first_result, workflow.result())
            self.assertEqual(workflow.result()["prediction"]["answer"], "abstain")
            self.assertIsNone(workflow.result()["prediction"]["release_ms"])
            self.assertNotIn("action", workflow.receipts.to_dict()["packets"])

    def test_reference_release_cannot_cross_a_declared_cut(self):
        workflow, _ = fixture("reference_a", cut_index=31)
        packet = to_dense(workflow)
        with self.assertRaises(ContractError):
            _bind(workflow, packet, neutral())


if __name__ == "__main__":
    unittest.main()
