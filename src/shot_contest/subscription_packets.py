"""Offline subscription packet isolation; no files, media decoding or transport.

This is a NEW candidate/reference scaffold, not the frozen Gemini candidate and
not an accepted reference protocol. OfflineAdapter is composed solely for its
metadata, frame-selection and response semantics. Its internal fixed model name
is never exported as the subscription identity or as a provider request.

Only issued Packet/BoundResponse objects may advance a workflow. The launcher
must preserve provider replies separately, verify the selected subscription UI
model and establish execution authority; this module does none of those things.
"""
from copy import deepcopy
from dataclasses import dataclass, field
import hashlib
import re

from .adapter import NativeFrame, NativeManifest, OfflineAdapter
from .contracts import (ContractError, PROMPTS, SealedJSON, canonical_json,
                        object_keys, schema_for, string, validate_response)


PACKET_VERSION = "shot-contest-subscription-packet-v1"
ROLES = frozenset({"candidate", "reference_a", "reference_b"})
STAGES = ("coarse", "neutral", "action")
REFERENCE_SUFFIX = (" This isolated reference workflow produces proposed source "
                    "judgments only; no reference acceptance or established truth is implied.")
PUBLIC_KEYS = frozenset({"packet_version", "stage", "instructions", "response_schema",
                         "metadata", "frames", "own_observations"})
METADATA_KEYS = frozenset({"period", "event_clock", "shooter", "team_ids", "roster",
                          "on_court_ids", "lineup_source"})
FRAME_KEYS = frozenset({"frame_id", "timestamp_ms", "width", "height", "sha256", "mime_type"})


def _require(condition, message):
    if not condition:
        raise ContractError(message)


def _sha(blob):
    return hashlib.sha256(blob).hexdigest()


@dataclass(frozen=True)
class Packet:
    """Private receipt and frame bindings are NEVER part of model-visible text."""
    stage: str
    public_payload: SealedJSON = field(repr=False)
    provenance: SealedJSON = field(repr=False)
    frame_bindings: tuple[NativeFrame, ...] = field(repr=False)
    _owner: object = field(repr=False, compare=False)

    @property
    def sha256(self):
        return self.provenance.sha256


@dataclass(frozen=True)
class BoundResponse:
    stage: str
    answer: SealedJSON = field(repr=False)
    provenance: SealedJSON = field(repr=False)
    _owner: object = field(repr=False, compare=False)


@dataclass(frozen=True)
class Attachment:
    frame_id: str
    timestamp_ms: float
    width: int
    height: int
    mime_type: str
    sha256: str
    data: bytes = field(repr=False)


@dataclass(frozen=True)
class EncodedRequest:
    """Provider-neutral prompt plus ordered, separately supplied attachments.

    There is deliberately no generic to_dict(): callers must not accidentally
    upload private receipt data. Images are signature/hash checked, not decoded.
    """
    stage: str
    prompt_text: str = field(repr=False)
    response_schema: SealedJSON = field(repr=False)
    attachments: tuple[Attachment, ...] = field(repr=False)
    private_receipt: SealedJSON = field(repr=False)


class SubscriptionWorkflow:
    """One shot in one isolated candidate or reference context.

    model_label is caller-declared, not proof of the actual subscription model.
    No other workflow's responses may be supplied, even if their public images
    and payloads happen to be identical. Reconstructing a workflow after process
    restart requires replay of its own saved responses through this API, not
    importing a different workflow's observations.
    """
    def __init__(self, role, workflow_id, model_label, shot_id, game_id, metadata, manifest):
        _require(role in ROLES, "Unknown workflow role")
        string(workflow_id, "private workflow ID")
        _require(isinstance(model_label, str) and
                 re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", model_label),
                 "Model label must be a plain declared label")
        _require(isinstance(manifest, NativeManifest), "NativeManifest required")
        self._adapter = OfflineAdapter(shot_id, game_id, metadata, manifest)
        self._identity = SealedJSON.seal({
            "packet_version": PACKET_VERSION, "role": role, "workflow_id": workflow_id,
            "declared_model_label": model_label,
            "evaluation_identity": f"subscription_{role}_v0_1/{model_label}",
            "private_input_sha256": self._adapter.receipts.to_dict()["private_input_sha256"],
            "reference_protocol_accepted": False})
        self._packets = {}
        self._responses = {}
        self._current = "coarse"
        self._result = None
        self._frames = {f"f{i:06d}": frame for i, frame in enumerate(manifest.frames)}

    @property
    def identity(self):
        return self._identity

    @property
    def role(self):
        return self._identity.to_dict()["role"]

    @property
    def receipts(self):
        return SealedJSON.seal({"identity": self._identity.to_dict(),
            "packets": {stage: packet.sha256 for stage, packet in self._packets.items()},
            "responses": {stage: response.provenance.sha256 for stage, response in self._responses.items()},
            "adapter_receipts": self._adapter.receipts.to_dict(),
            "result_sha256": self._result.sha256 if self._result is not None else None})

    def _parents(self, stage):
        return {prior: self._responses[prior].provenance.sha256
                for prior in STAGES[:STAGES.index(stage)]}

    def _issue(self, original):
        value = original.to_dict()
        stage = value["stage"]
        metadata = value["metadata"]
        metadata.pop("shot_id")  # Even the old opaque shot alias is not exported.
        public = SealedJSON.seal({"packet_version": PACKET_VERSION, "stage": stage,
            "instructions": PROMPTS[stage] + (REFERENCE_SUFFIX if self.role != "candidate" else ""),
            "response_schema": value["response_schema"], "metadata": metadata,
            "frames": value["frames"], "own_observations": value["shared_observations"]})
        provenance = SealedJSON.seal({"workflow_sha256": self._identity.sha256, "stage": stage,
            "public_payload_sha256": public.sha256, "own_parent_responses": self._parents(stage),
            "adapter_packet_sha256": original.sha256})
        if stage in self._packets:
            packet = self._packets[stage]
            _require(packet.public_payload == public and packet.provenance == provenance,
                     "Cannot replace an issued packet")
            return packet
        packet = Packet(stage, public, provenance,
                        tuple(self._frames[f["frame_id"]] for f in value["frames"]), self)
        self._packets[stage] = packet
        self._current = stage
        self._validate_packet(packet, active=False)
        return packet

    def _validate_packet(self, packet, *, active):
        _require(isinstance(packet, Packet) and packet._owner is self and
                 self._packets.get(packet.stage) is packet,
                 "Packet is not issued by this workflow")
        if active:
            _require(self._result is None and self._current == packet.stage and
                     packet.stage not in self._responses,
                     "Packet stage is stale or already answered")
        value = packet.public_payload.to_dict()
        object_keys(value, PUBLIC_KEYS)
        _require(value["packet_version"] == PACKET_VERSION and value["stage"] == packet.stage,
                 "Packet version/stage changed")
        _require(value["instructions"] == PROMPTS[packet.stage] +
                 (REFERENCE_SUFFIX if self.role != "candidate" else ""), "Instructions changed")
        _require(value["response_schema"] == schema_for(packet.stage), "Response schema changed")
        object_keys(value["metadata"], METADATA_KEYS)
        expected_metadata = self._adapter._metadata.to_dict()
        expected_metadata.pop("shot_id")
        _require(value["metadata"] == expected_metadata, "Public metadata changed")
        frames = value["frames"]
        _require(isinstance(frames, list) and len(frames) == len(packet.frame_bindings) and bool(frames),
                 "Frame bindings changed")
        for item, frame in zip(frames, packet.frame_bindings):
            object_keys(item, FRAME_KEYS)
            _require(re.fullmatch(r"f\d{6}", item["frame_id"]) is not None and
                     self._frames.get(item["frame_id"]) == frame, "Frame ownership changed")
            _require(item == {"frame_id": item["frame_id"], "timestamp_ms": frame.timestamp_ms,
                              "width": frame.width, "height": frame.height, "sha256": frame.sha256,
                              "mime_type": frame.mime_type}, "Frame metadata changed")
        _require(len({f["frame_id"] for f in frames}) == len(frames), "Duplicate frame")
        expected_own = self._responses["neutral"].answer.to_dict() if packet.stage == "action" else None
        _require(value["own_observations"] == expected_own, "Foreign or stale observations")
        expected_provenance = {"workflow_sha256": self._identity.sha256, "stage": packet.stage,
            "public_payload_sha256": packet.public_payload.sha256, "own_parent_responses": self._parents(packet.stage),
            "adapter_packet_sha256": self._adapter.receipts.to_dict()["requests"][packet.stage]}
        _require(packet.provenance.to_dict() == expected_provenance, "Packet provenance changed")
        return value

    def coarse_request(self):
        return self._issue(self._adapter.coarse_request())

    def bind_response(self, packet, raw_answer, *, source_binding):
        """Bind one structurally/semantically valid answer; no changed-answer retry.

        source_binding must be issued by the transport from its actual isolated
        context/trace, never by the model or relabeled from a different context.
        This checks the declared binding, not the truth of external UI execution.
        The external recorder must retain the original reply even on rejection.
        Idempotent rebinding of the identical saved answer does not dispatch.
        """
        self._validate_packet(packet, active=False)
        object_keys(source_binding, {"workflow_sha256", "workflow_role", "request_sha256",
                                     "stage", "answer_sha256"})
        expected_source = {"workflow_sha256": self._identity.sha256, "workflow_role": self.role,
                           "request_sha256": packet.sha256, "stage": packet.stage}
        _require({k: source_binding[k] for k in expected_source} == expected_source,
                 "Response source belongs to a different workflow/request")
        answer = SealedJSON.seal(validate_response(raw_answer, schema_for(packet.stage)))
        _require(source_binding["answer_sha256"] == answer.sha256, "Response source answer hash changed")
        if packet.stage in self._responses:
            existing = self._responses[packet.stage]
            _require(existing.answer == answer, "Cannot replace a bound response")
            return existing
        self._validate_packet(packet, active=True)
        # Validate without advancing the live composed adapter. Only the next
        # stage method records its own preceding answer on that adapter.
        probe = deepcopy(self._adapter)
        {"coarse": probe.dense_request, "neutral": probe.action_request,
         "action": probe.complete}[packet.stage](answer.to_dict())
        provenance = SealedJSON.seal({"workflow_sha256": self._identity.sha256,
            "request_sha256": packet.sha256, "stage": packet.stage,
            "answer_sha256": answer.sha256, "source_binding": source_binding})
        response = BoundResponse(packet.stage, answer, provenance, self)
        self._responses[packet.stage] = response
        return response

    def _own_response(self, response, stage):
        _require(isinstance(response, BoundResponse) and response._owner is self and
                 response.stage == stage and self._responses.get(stage) is response,
                 "Foreign, unbound or stale workflow response")
        expected = {"workflow_sha256": self._identity.sha256,
                    "request_sha256": self._packets[stage].sha256, "stage": stage,
                    "answer_sha256": response.answer.sha256,
                    "source_binding": {"workflow_sha256": self._identity.sha256, "workflow_role": self.role,
                                       "request_sha256": self._packets[stage].sha256, "stage": stage,
                                       "answer_sha256": response.answer.sha256}}
        _require(response.provenance.to_dict() == expected, "Response provenance changed")
        return response.answer.to_dict()

    def dense_request(self, response):
        data = self._own_response(response, "coarse")
        if self._result is not None and "neutral" not in self._packets:
            return None  # Replaying a sealed coarse abstention never changes it.
        original = self._adapter.dense_request(data)
        if original is None:
            self._close(self._adapter.stopped_prediction())
            return None
        return self._issue(original)

    def action_request(self, response):
        data = self._own_response(response, "neutral")
        if self._result is not None and "action" not in self._packets:
            return None  # Replaying a sealed neutral abstention never changes it.
        original = self._adapter.action_request(data)
        if original is None:
            self._close(self._adapter.stopped_prediction())
            return None
        return self._issue(original)

    def _close(self, normalized):
        value = SealedJSON.seal({"kind": "candidate_prediction" if self.role == "candidate" else "reference_proposal",
            "accepted": False, "reference_protocol_accepted": False,
            "evaluation_identity": self._identity.to_dict()["evaluation_identity"],
            "workflow_role": self.role, "workflow_sha256": self._identity.sha256,
            "prediction": normalized, "diagnostics": self._adapter.diagnostics.to_dict()})
        _require(self._result is None or self._result == value, "Cannot replace a workflow result")
        self._result = value
        self._current = None
        return value.to_dict()

    def finish(self, response):
        data = self._own_response(response, "action")
        if self._result is not None:
            return self._result.to_dict()
        return self._close(self._adapter.complete(data))

    def result(self):
        _require(self._result is not None, "Workflow has no completed result")
        return self._result.to_dict()

    def baseline_prediction(self):
        _require(self.role == "candidate", "Reference workflows do not import a candidate baseline")
        return self._adapter.baseline_prediction()


def validate_packet(packet):
    """Reject forged, foreign, extra-field or stale packets before serialization."""
    _require(isinstance(packet, Packet) and isinstance(packet._owner, SubscriptionWorkflow),
             "Issued Packet required")
    return packet._owner._validate_packet(packet, active=True)


def encode_request(packet, frame_bytes):
    """No I/O: encode strict text and attach all supplied images in native order."""
    value = validate_packet(packet)
    _require(type(frame_bytes) is dict and set(frame_bytes) == {f["frame_id"] for f in value["frames"]},
             "Image keys must exactly match this packet")
    attachments = []
    for item in value["frames"]:
        blob = frame_bytes[item["frame_id"]]
        _require(isinstance(blob, bytes) and bool(blob) and _sha(blob) == item["sha256"],
                 "Image bytes do not match frame hash")
        signature_ok = ((item["mime_type"] == "image/png" and blob.startswith(b"\x89PNG\r\n\x1a\n")) or
                        (item["mime_type"] == "image/jpeg" and blob.startswith(b"\xff\xd8\xff")))
        _require(signature_ok, "Image signature does not match declared MIME type")
        attachments.append(Attachment(item["frame_id"], item["timestamp_ms"], item["width"],
                                      item["height"], item["mime_type"], item["sha256"], blob))
    # Hashes and MIME types live in the private attachment receipt; the model
    # only receives opaque frame IDs, timing, dimensions and the actual images.
    public_text = {"packet_version": value["packet_version"], "stage": value["stage"],
                   "instructions": value["instructions"], "metadata": value["metadata"],
                   "frames": [{k: f[k] for k in ("frame_id", "timestamp_ms", "width", "height")}
                              for f in value["frames"]],
                   "own_observations": value["own_observations"],
                   "response_schema": value["response_schema"]}
    text = canonical_json(public_text)
    receipt = SealedJSON.seal({"packet_sha256": packet.sha256,
        "public_payload_sha256": packet.public_payload.sha256,
        "workflow_sha256": packet._owner.identity.sha256,
        "evaluation_identity": packet._owner.identity.to_dict()["evaluation_identity"],
        "stage": packet.stage, "text_sha256": _sha(text.encode()),
        "ordered_attachments": [{"frame_id": a.frame_id, "sha256": a.sha256, "bytes": len(a.data),
                                  "mime_type": a.mime_type} for a in attachments],
        "sent": False, "reference_protocol_accepted": False})
    return EncodedRequest(packet.stage, text, SealedJSON.seal(value["response_schema"]),
                          tuple(attachments), receipt)
