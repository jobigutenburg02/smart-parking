"""Confirm a recorded plate track crossing a marked passage line."""

import math

MAX_GAP_SECONDS = 1.0
MAX_TRACK_SECONDS = 5.0
MAX_STEP = 0.30
MAX_HORIZONTAL_STEP = 0.18
BACKTRACK_TOLERANCE = 0.04
LINE_MARGIN = 0.015
MIN_TRAVEL = 0.06


def normalize_text(text):
    return "".join(character for character in text.upper() if character.isalnum())


def signed_distance(y, line_y, direction):
    return (y - line_y) * (1 if direction == "Toward bottom" else -1)


def continuous(previous, current, line_y, direction):
    elapsed = current["seconds"] - previous["seconds"]
    dx = current["x"] - previous["x"]
    dy = current["y"] - previous["y"]
    progress = signed_distance(current["y"], line_y, direction) - signed_distance(
        previous["y"], line_y, direction
    )
    return (
        0 < elapsed <= MAX_GAP_SECONDS
        and abs(dx) <= MAX_HORIZONTAL_STEP
        and math.hypot(dx, dy) <= MAX_STEP
        and progress >= -BACKTRACK_TOLERANCE
    )


def validate_crossing(evidence, plate_text):
    """Validate the stored observations for the ticket's plate and direction."""
    if not evidence or evidence.get("direction") not in ("Toward bottom", "Toward top"):
        return False
    target = normalize_text(plate_text)
    observations = evidence.get("observations", [])
    line_y = evidence.get("line_y")
    if not target or evidence.get("plate_text") != target or not isinstance(line_y, (int, float)):
        return False
    if not 0 < line_y < 1 or len(observations) < 4:
        return False
    try:
        for point in observations:
            if point["plate_text"] != target or not all(
                math.isfinite(point[key]) for key in ("seconds", "x", "y")
            ):
                return False
            if point["seconds"] < 0 or not (0 <= point["x"] <= 1 and 0 <= point["y"] <= 1):
                return False
        if any(not continuous(a, b, line_y, evidence["direction"])
               for a, b in zip(observations, observations[1:])):
            return False
        if observations[-1]["seconds"] - observations[0]["seconds"] > MAX_TRACK_SECONDS:
            return False
        distances = [signed_distance(p["y"], line_y, evidence["direction"]) for p in observations]
        before = [i for i, d in enumerate(distances) if d <= -LINE_MARGIN]
        after = [i for i, d in enumerate(distances) if d >= LINE_MARGIN]
        return (
            len(before) >= 2 and len(after) >= 2 and max(before) < min(after)
            and distances[after[-1]] - distances[before[0]] >= MIN_TRAVEL
            and evidence.get("opened_at") == observations[0]["seconds"]
            and evidence.get("passed_at") == observations[-1]["seconds"]
        )
    except (KeyError, TypeError, ValueError):
        return False


def detect_crossing(frames, line_y, direction, plate_text):
    """Track one OCR plate across sampled frames containing normalized centers."""
    if direction not in ("Toward bottom", "Toward top"):
        raise ValueError("Choose a valid travel direction.")
    target = normalize_text(plate_text)
    track = []
    for seconds, candidates in frames:
        candidates = [p for p in candidates if p["plate_text"] == target]
        if not candidates:
            continue
        if track:
            previous = track[-1]
            candidates.sort(key=lambda p: math.hypot(p["x"] - previous["x"], p["y"] - previous["y"]))
            candidate = candidates[0]
            if not continuous(previous, candidate, line_y, direction):
                track = []
        else:
            candidate = candidates[0]
        distance = signed_distance(candidate["y"], line_y, direction)
        if not track:
            if distance > -LINE_MARGIN:
                continue
            track = [candidate]
        else:
            track.append(candidate)
        if track[-1]["seconds"] - track[0]["seconds"] > MAX_TRACK_SECONDS:
            track = [candidate] if distance <= -LINE_MARGIN else []
            continue
        if distance <= -LINE_MARGIN and any(
            signed_distance(p["y"], line_y, direction) >= LINE_MARGIN for p in track[:-1]
        ):
            track = [candidate]
            continue
        evidence = {
            "plate_text": target, "line_y": line_y, "direction": direction,
            "opened_at": track[0]["seconds"], "passed_at": track[-1]["seconds"],
            "observations": list(track),
        }
        if validate_crossing(evidence, target):
            return evidence
    return None
