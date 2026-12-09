"""Deterministic image-space control using sealed model observations only.

No court distance, causal defensive credit, or no-challenge classifier is implied.
The adapter validates observation contracts before calling this pure function.
"""
from .contracts import ContractError, SealedJSON, prediction


def stable_nearest_visible_head(observations, frame_lookup, *, shot_id, game_id,
                                player_id_map, shooter_team_id):
    """One stable unique visible head nearest the shooter, or abstention.

    Integer box-center distance uses original aspect ratio. The common factor
    1/(2*1000)^2 is omitted, preserving exact ordering and exact ties.
    Every visible possible opposing player needs usable geometry. Unseen players
    need not be invented and all five defenders need not be on camera.
    """
    release_ms = None
    trace = []

    def finish(reason, name=None):
        result = prediction(shot_id, game_id, answer="challenge" if name else "abstain",
                            names=[name] if name else [], set_complete=bool(name),
                            release_ms=release_ms)
        return SealedJSON.seal({"prediction": result, "reasons": [reason],
                               "distance_trace": trace,
                               "rule": "stable_unique_nearest_visible_head_v1"})

    if observations["decision"] == "abstain":
        return finish("shared_observation_abstention")
    actors = {a["actor_id"]: a for a in observations["actors"]}
    release = observations["release"]
    start, end = (frame_lookup[release[k]].timestamp_ms
                  for k in ("last_supported_frame", "first_free_frame"))
    if start >= end:
        raise ContractError("Invalid sealed release bracket")
    release_ms = [start, end]
    shooter = observations["shooter_actor_id"]
    if shooter is None or shooter not in actors:
        return finish("shooter_anchor_unknown")
    winner = None
    for frame in observations["frames"]:
        if not frame["census_complete"]:
            return finish("visible_player_census_uncertain")
        anchors = {a["actor_id"]: a for a in frame["players"]}
        if any(actors[actor]["team_id"] is None for actor in anchors):
            return finish("visible_player_team_unknown")
        if shooter not in anchors or anchors[shooter]["head_state"] != "usable":
            return finish("shooter_anchor_unknown")
        opponents = [actor for actor in anchors if actors[actor]["team_id"] != shooter_team_id]
        if not opponents:
            return finish("no_visible_opposing_candidate")
        if any(anchors[actor]["head_state"] != "usable" for actor in opponents):
            return finish("competing_head_anchor_unknown")
        source = frame_lookup[frame["frame_id"]]
        box = anchors[shooter]["head_box"]
        sx, sy = box[0] + box[2], box[1] + box[3]
        distances = {}
        for actor in opponents:
            target = anchors[actor]["head_box"]
            dx, dy = target[0] + target[2] - sx, target[1] + target[3] - sy
            distances[actor] = source.width ** 2 * dx ** 2 + source.height ** 2 * dy ** 2
        nearest_distance = min(distances.values())
        closest = [actor for actor, distance in distances.items() if distance == nearest_distance]
        trace.append({"frame_id": frame["frame_id"], "scaled_squared_image_distances": distances,
                      "nearest_actor_ids": closest})
        if len(closest) != 1:
            return finish("exact_distance_tie")
        if winner is not None and winner != closest[0]:
            return finish("nearest_actor_switch")
        winner = closest[0]
    if winner is None:
        return finish("missing_release_observations")
    actor = actors[winner]
    if actor["identity_status"] != "resolved" or actor["player_id"] not in player_id_map:
        return finish("nearest_identity_unknown")
    return finish("stable_unique_nearest_visible_head", player_id_map[actor["player_id"]])
