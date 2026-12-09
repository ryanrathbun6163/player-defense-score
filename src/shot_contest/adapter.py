"""Offline, metadata-only three-stage request builder and response validator.

This module never opens paths, decodes media, reads credentials, or sends requests.
Image bytes must be supplied separately to a future, explicitly authorized transport.
"""
from dataclasses import dataclass
from decimal import Decimal
import re

from .contracts import (ACTION_SCHEMA, COARSE_SCHEMA, NEUTRAL_SCHEMA, CONTRACT_VERSION,
                        MODEL_ID, PROMPTS, ContractError, MissingInputError,
                        SealedJSON, boolean, number, object_keys, parse_response,
                        prediction, schema_for, string, validate_response)


@dataclass(frozen=True)
class NativeFrame:
    native_id: str
    timestamp_ms: float
    width: int
    height: int
    sha256: str
    mime_type: str = "image/png"
    source_ref: str | None = None  # Private caller binding, never a model part.
    cut_before: bool = False

    def __post_init__(self):
        string(self.native_id); number(self.timestamp_ms); boolean(self.cut_before)
        if any(type(v) is not int or v <= 0 for v in (self.width, self.height)):
            raise ContractError("Invalid image dimensions")
        if not isinstance(self.sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", self.sha256):
            raise ContractError("Frame content SHA-256 required")
        if self.mime_type not in {"image/png", "image/jpeg"}:
            raise ContractError("Unsupported image MIME type")
        if self.source_ref is not None:
            string(self.source_ref, "private source reference")


@dataclass(frozen=True)
class NativeManifest:
    frames: tuple[NativeFrame, ...]
    clip_start_ms: float = 0
    clip_end_ms: float = 8000
    complete: bool = False

    def __post_init__(self):
        object.__setattr__(self, "frames", tuple(self.frames))
        number(self.clip_start_ms); number(self.clip_end_ms); boolean(self.complete)
        if not self.complete or not self.frames:
            raise MissingInputError("A complete ordered native-frame manifest is required")
        if any(not isinstance(f, NativeFrame) for f in self.frames):
            raise ContractError("Manifest entries must be NativeFrame records")
        if self.clip_start_ms >= self.clip_end_ms:
            raise ContractError("Invalid clip interval")
        if len({f.native_id for f in self.frames}) != len(self.frames):
            raise ContractError("Duplicate native frame identity")
        times = [f.timestamp_ms for f in self.frames]
        if any(a >= b for a, b in zip(times, times[1:])):
            raise ContractError("Native timestamps must be strictly increasing")
        if times[0] < self.clip_start_ms or times[-1] >= self.clip_end_ms:
            raise ContractError("Frame outside half-open clip interval")


def select_coarse_frames(manifest):
    """4 Hz grid, nearest native timestamp, ties earlier; no repeats/interpolation."""
    start, end = Decimal(str(manifest.clip_start_ms)), Decimal(str(manifest.clip_end_ms))
    times = [Decimal(str(f.timestamp_ms)) for f in manifest.frames]
    chosen = []
    target = start
    while target < end:
        index = min(range(len(times)), key=lambda i: (abs(times[i] - target), times[i]))
        if index in chosen:
            raise MissingInputError("Native manifest cannot supply distinct 4 Hz coarse frames")
        chosen.append(index)
        target += Decimal(250)
    return tuple(manifest.frames[i] for i in chosen)


def select_dense_frames(manifest, nominated_native_id):
    matches = [f for f in manifest.frames if f.native_id == nominated_native_id]
    if len(matches) != 1:
        raise ContractError("Unknown nomination")
    center = Decimal(str(matches[0].timestamp_ms))
    return tuple(f for f in manifest.frames if center - 1000 <= Decimal(str(f.timestamp_ms)) <= center + 1000)


def _list(value):
    if not isinstance(value, list):
        raise ContractError("Expected array")


def _named_text(value):
    string(value)
    if len(value) > 100 or any(c in value for c in "/\\\r\n:"):
        raise ContractError("Name/jersey is not a plain display field")


class OfflineAdapter:
    def __init__(self, shot_id, game_id, metadata, manifest, *, model=MODEL_ID):
        self.shot_id, self.game_id = string(shot_id), string(game_id)
        self.manifest, self.model = manifest, string(model)
        if not isinstance(manifest, NativeManifest):
            raise ContractError("NativeManifest required")
        if model != MODEL_ID:
            raise ContractError("This version freezes the proposed model ID")
        if Decimal(str(manifest.clip_end_ms)) - Decimal(str(manifest.clip_start_ms)) != 8000:
            raise ContractError("This test contract requires an eight-second supplied clip")
        self._config = SealedJSON.seal({"model": model})
        self._input_receipt = SealedJSON.seal({"shot_id": shot_id, "game_id": game_id,
            "metadata": metadata, "manifest": {"clip_start_ms": manifest.clip_start_ms,
            "clip_end_ms": manifest.clip_end_ms, "complete": manifest.complete,
            "frames": [f.__dict__ for f in manifest.frames]}})
        object_keys(metadata, {"period", "event_clock", "shooter_id", "shooter_name",
                               "shooter_team_id", "team_ids", "roster"},
                    {"on_court_ids", "lineup_source"})
        if type(metadata["period"]) is not int or metadata["period"] < 1:
            raise ContractError("Invalid period")
        if not isinstance(metadata["event_clock"], str) or not re.fullmatch(r"\d{1,2}:[0-5]\d(?:\.\d+)?", metadata["event_clock"]):
            raise ContractError("Event clock must be MM:SS[.fraction]")
        teams = metadata["team_ids"]; _list(teams)
        if len(teams) != 2 or len(set(teams)) != 2:
            raise ContractError("Exactly two distinct team IDs required")
        for team in teams:
            string(team)
        team_alias = {team: f"t{i:02d}" for i, team in enumerate(teams)}
        roster = metadata["roster"]; _list(roster)
        if not roster:
            raise MissingInputError("Official roster context required")
        player_alias, public_roster, private_players = {}, [], {}
        for index, row in enumerate(roster):
            object_keys(row, {"player_id", "name", "jersey", "team_id"})
            player = string(row["player_id"])
            if player in player_alias or row["team_id"] not in team_alias:
                raise ContractError("Duplicate player or unknown roster team")
            _named_text(row["name"]); _named_text(row["jersey"])
            alias = f"p{index:04d}"; player_alias[player] = alias
            private_players[alias] = player
            public_roster.append({"player_id": alias, "name": row["name"], "jersey": row["jersey"],
                                  "team_id": team_alias[row["team_id"]]})
        shooter = [r for r in roster if r["player_id"] == metadata["shooter_id"]]
        if len(shooter) != 1 or shooter[0]["name"] != metadata["shooter_name"] or shooter[0]["team_id"] != metadata["shooter_team_id"]:
            raise ContractError("Shooter does not match official roster metadata")
        lineup = metadata.get("on_court_ids")
        source = metadata.get("lineup_source", "not_provided")
        if source not in {"official_pbp", "official_gamebook", "not_provided"}:
            raise ContractError("Unapproved lineup provenance")
        public_lineup = None
        if lineup is not None:
            if not isinstance(lineup, dict) or set(lineup) != set(teams) or source == "not_provided":
                raise ContractError("Invalid lineup metadata")
            public_lineup = {}
            for team, ids in lineup.items():
                _list(ids)
                allowed = {r["player_id"] for r in roster if r["team_id"] == team}
                if len(ids) != 5 or len(set(ids)) != 5 or not set(ids) <= allowed:
                    raise ContractError("Lineup must contain five unique roster IDs per team")
                public_lineup[team_alias[team]] = [player_alias[p] for p in ids]
        elif source != "not_provided":
            raise ContractError("Missing lineup must retain missing provenance")
        public = {"shot_id": "s0000", "period": metadata["period"], "event_clock": metadata["event_clock"],
                  "shooter": {"player_id": player_alias[metadata["shooter_id"]], "name": metadata["shooter_name"],
                              "team_id": team_alias[metadata["shooter_team_id"]]},
                  "team_ids": list(team_alias.values()), "roster": public_roster,
                  "on_court_ids": public_lineup, "lineup_source": source}
        self._metadata = SealedJSON.seal(public)
        self._private_players = SealedJSON.seal(private_players)
        self._frame_tokens = {f.native_id: f"f{i:06d}" for i, f in enumerate(manifest.frames)}
        self._frames = {self._frame_tokens[f.native_id]: f for f in manifest.frames}
        self._requests, self._responses = {}, {}
        self._diagnostics = []

    @property
    def receipts(self):
        return SealedJSON.seal({"requests": {k: v.sha256 for k, v in self._requests.items()},
                                "responses": {k: v.sha256 for k, v in self._responses.items()},
                                "private_input_sha256": self._input_receipt.sha256,
                                "contract_version": CONTRACT_VERSION})

    @property
    def diagnostics(self):
        return SealedJSON.seal(self._diagnostics)

    @property
    def private_frame_bindings(self):
        return SealedJSON.seal({token: {"native_id": f.native_id, "source_ref": f.source_ref}
                                for token, f in self._frames.items()})

    def _packet(self, stage, frames, shared=None):
        payload = {"contract_version": CONTRACT_VERSION, "stage": stage, "model": self._config.to_dict()["model"],
                   "instructions": PROMPTS[stage], "response_schema": schema_for(stage),
                   "metadata": self._metadata.to_dict(),
                   "frames": [{"frame_id": self._frame_tokens[f.native_id], "timestamp_ms": f.timestamp_ms,
                               "width": f.width, "height": f.height, "sha256": f.sha256,
                               "mime_type": f.mime_type} for f in frames], "shared_observations": shared}
        sealed = SealedJSON.seal(payload)
        if stage in self._requests and self._requests[stage] != sealed:
            raise ContractError("Cannot replace a prepared stage request")
        self._requests[stage] = sealed
        return sealed

    def _seal_response(self, stage, response):
        sealed = SealedJSON.seal(response)
        if stage in self._responses and self._responses[stage] != sealed:
            raise ContractError("Cannot overwrite a sealed response or retry with a changed answer")
        self._responses[stage] = sealed

    def coarse_request(self):
        return self._packet("coarse", select_coarse_frames(self.manifest))

    def dense_request(self, coarse_response):
        if "coarse" not in self._requests:
            raise ContractError("Prepare coarse request first")
        data = validate_response(coarse_response, COARSE_SCHEMA)
        if data["decision"] not in {"located", "abstain"} or data["reason"] not in COARSE_SCHEMA["properties"]["reason"]["enum"]:
            raise ContractError("Invalid coarse decision/reason")
        allowed = {f["frame_id"] for f in self._requests["coarse"].to_dict()["frames"]}
        if data["decision"] == "abstain":
            if data["frame_id"] is not None or data["reason"] == "located":
                raise ContractError("Invalid coarse abstention")
            self._seal_response("coarse", data)
            self._diagnostics.append({"stage": "coarse", "reason": data["reason"]})
            return None
        if data["frame_id"] not in allowed or data["reason"] != "located":
            raise ContractError("Nomination must be a supplied coarse frame")
        self._seal_response("coarse", data)
        return self._packet("neutral", select_dense_frames(self.manifest, self._frames[data["frame_id"]].native_id))

    def _release_tokens(self, release):
        object_keys(release, {"last_supported_frame", "first_free_frame"})
        frames = [f["frame_id"] for f in self._requests["neutral"].to_dict()["frames"]]
        try:
            left, right = (frames.index(release[k]) for k in ("last_supported_frame", "first_free_frame"))
        except ValueError as exc:
            raise ContractError("Release must use supplied dense frames") from exc
        if left >= right:
            raise ContractError("Release bracket must be ordered and have positive duration")
        if any(self._frames[token].cut_before for token in frames[left + 1:right + 1]):
            raise ContractError("Release bracket crosses a declared cut")
        return frames[left:right + 1]

    def action_request(self, neutral_response):
        if "neutral" not in self._requests:
            raise ContractError("Prepare dense request first")
        data = validate_response(neutral_response, NEUTRAL_SCHEMA)
        if data["decision"] not in {"observed", "abstain"} or data["reason"] not in NEUTRAL_SCHEMA["properties"]["reason"]["enum"]:
            raise ContractError("Invalid neutral decision/reason")
        _list(data["actors"]); _list(data["frames"])
        if data["decision"] == "abstain":
            if data["release"] is not None or data["shooter_actor_id"] is not None or data["actors"] or data["frames"] or data["reason"] == "observed":
                raise ContractError("Neutral abstention cannot carry resolved observations")
            self._seal_response("neutral", data)
            self._diagnostics.append({"stage": "neutral", "reason": data["reason"]})
            return None
        if data["reason"] != "observed":
            raise ContractError("Observed record needs observed reason")
        expected_frames = self._release_tokens(data["release"])
        roster = {p["player_id"]: p for p in self._metadata.to_dict()["roster"]}
        teams = set(self._metadata.to_dict()["team_ids"])
        dense_ids = {f["frame_id"] for f in self._requests["neutral"].to_dict()["frames"]}
        actors, named = {}, set()
        for actor in data["actors"]:
            object_keys(actor, {"actor_id", "player_id", "team_id", "identity_status", "identity_basis", "identity_frame_ids"})
            actor_id = string(actor["actor_id"])
            if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,31}", actor_id) or actor_id in actors:
                raise ContractError("Invalid/duplicate local actor identity")
            if actor["team_id"] is not None and actor["team_id"] not in teams:
                raise ContractError("Unknown team alias")
            player = actor["player_id"]
            basis = actor["identity_basis"]
            evidence = actor["identity_frame_ids"]; _list(evidence)
            if any(not isinstance(f, str) or f not in dense_ids for f in evidence) or len(evidence) != len(set(evidence)):
                raise ContractError("Identity support must name unique supplied dense frames")
            if basis not in {"readable_jersey", "continuous_trace", "appearance", "roster_elimination", "unknown"}:
                raise ContractError("Unknown identity basis")
            if player is None:
                if actor["identity_status"] != "unknown" or basis != "unknown" or evidence:
                    raise ContractError("Missing identity cannot be resolved")
            elif player not in roster or player in named or actor["identity_status"] != "resolved" or actor["team_id"] != roster[player]["team_id"]:
                raise ContractError("Invalid/duplicate roster identity or team")
            else:
                if basis == "unknown" or not evidence:
                    raise ContractError("Resolved identity needs labeled basis and supporting frames")
                named.add(player)
            actors[actor_id] = actor
        shooter = data["shooter_actor_id"]
        if shooter is not None and (shooter not in actors or actors[shooter]["player_id"] != self._metadata.to_dict()["shooter"]["player_id"]):
            raise ContractError("Shooter actor must map to supplied shooter")
        seen_frames = []
        for frame in data["frames"]:
            object_keys(frame, {"frame_id", "census_complete", "players"}); boolean(frame["census_complete"]); _list(frame["players"])
            seen_frames.append(frame["frame_id"]); seen_actors = set()
            for anchor in frame["players"]:
                object_keys(anchor, {"actor_id", "head_state", "head_box"})
                if anchor["actor_id"] not in actors or anchor["actor_id"] in seen_actors:
                    raise ContractError("Unknown/duplicate frame actor")
                seen_actors.add(anchor["actor_id"])
                if anchor["head_state"] not in {"usable", "uncertain", "not_visible"}:
                    raise ContractError("Invalid head state")
                box = anchor["head_box"]
                if anchor["head_state"] == "usable":
                    if not isinstance(box, list) or len(box) != 4 or any(type(v) is not int or not 0 <= v <= 1000 for v in box) or box[0] >= box[2] or box[1] >= box[3]:
                        raise ContractError("Usable head needs a bounded normalized integer box")
                elif box is not None:
                    raise ContractError("Unknown head geometry must stay null")
        if seen_frames != expected_frames:
            raise ContractError("Observations must cover every native bracket frame, in order")
        self._seal_response("neutral", data)
        dense = [self._frames[f["frame_id"]] for f in self._requests["neutral"].to_dict()["frames"]]
        return self._packet("action", dense, data)

    def _release_ms(self, release):
        if release is None:
            return None
        return [self._frames[release[k]].timestamp_ms for k in ("last_supported_frame", "first_free_frame")]

    def complete(self, action_response):
        if "action" not in self._requests:
            raise ContractError("No action stage was prepared")
        data = validate_response(action_response, ACTION_SCHEMA)
        if data["answer"] not in {"challenge", "none", "abstain"} or data["reason"] not in ACTION_SCHEMA["properties"]["reason"]["enum"]:
            raise ContractError("Invalid action answer/reason")
        for key in ["unnamed_challenge", "set_complete", "absence_view_sufficient"]:
            boolean(data[key])
        ids = data["challenger_actor_ids"]; _list(ids)
        if any(not isinstance(i, str) for i in ids) or len(ids) != len(set(ids)):
            raise ContractError("Duplicate/invalid actor claims")
        neutral = self._responses["neutral"].to_dict()
        evidence = data["evidence_frame_ids"]; _list(evidence)
        expected_evidence = [f["frame_id"] for f in neutral["frames"]]
        if evidence != expected_evidence and not (data["answer"] == "abstain" and evidence == []):
            raise ContractError("Action evidence must cover the entire sealed native bracket")
        valid_reasons = {"challenge": {"supported", "supported_partial", "identity_unknown"},
                         "none": {"no_visible_challenge"},
                         "abstain": {"insufficient_view", "identity_unknown", "timing_unknown", "upstream_conflict"}}
        if data["reason"] not in valid_reasons[data["answer"]]:
            raise ContractError("Action reason contradicts answer")
        if data["release"] != neutral["release"] and not (data["answer"] == "abstain" and data["release"] is None):
            raise ContractError("Action cannot repair the shared release interval")
        actors = {a["actor_id"]: a for a in neutral["actors"]}
        own_team = self._metadata.to_dict()["shooter"]["team_id"]
        roster_map = self._private_players.to_dict(); names = []; unnamed_actors = []
        for actor_id in ids:
            if actor_id not in actors or actors[actor_id]["team_id"] in {None, own_team}:
                raise ContractError("Challenger must be an observed opposing actor")
            if any(actor_id not in {a["actor_id"] for a in f["players"]} for f in neutral["frames"]):
                raise ContractError("Credited actor must be observed in every native bracket frame")
            player = actors[actor_id]["player_id"]
            if player is None:
                unnamed_actors.append(actor_id)
                if not data["unnamed_challenge"]:
                    raise ContractError("Unresolved actor must remain an unnamed challenge")
            else:
                names.append(roster_map[player])
        if data["unnamed_challenge"] != bool(unnamed_actors):
            raise ContractError("Unnamed challenge requires a distinct credited unresolved opposing actor")
        if data["answer"] == "none" and (not data["absence_view_sufficient"] or not all(f["census_complete"] for f in neutral["frames"])):
            raise ContractError("None requires explicit adequate absence view and complete visible census")
        normalized_release = data["release"]
        release_origin = "action_echo"
        if data["answer"] == "abstain" and data["release"] is None and data["reason"] in {"insufficient_view", "identity_unknown"}:
            normalized_release = neutral["release"]
            release_origin = "sealed_neutral_retained_for_action_abstention"
        result = prediction(self.shot_id, self.game_id, answer=data["answer"], names=names,
                            unnamed=data["unnamed_challenge"], set_complete=data["set_complete"],
                            release_ms=self._release_ms(normalized_release))
        self._seal_response("action", data)
        self._diagnostics.append({"stage": "action", "reason": data["reason"], "release_origin": release_origin})
        return result

    def stopped_prediction(self, *, status="complete", reason="insufficient_evidence"):
        if status == "complete" and not any(r.to_dict().get("decision") == "abstain" for r in self._responses.values()):
            raise ContractError("Completed abstention requires a sealed model abstention")
        self._diagnostics.append({"stage": "pipeline", "reason": string(reason), "status": status})
        return prediction(self.shot_id, self.game_id, status=status)

    def baseline_result(self):
        from .baseline import stable_nearest_visible_head
        if "neutral" not in self._responses:
            raise ContractError("Baseline requires sealed neutral observations")
        return stable_nearest_visible_head(self._responses["neutral"].to_dict(), self._frames,
                                           shot_id=self.shot_id, game_id=self.game_id,
                                           player_id_map=self._private_players.to_dict(),
                                           shooter_team_id=self._metadata.to_dict()["shooter"]["team_id"])

    def baseline_prediction(self):
        return self.baseline_result().to_dict()["prediction"]
