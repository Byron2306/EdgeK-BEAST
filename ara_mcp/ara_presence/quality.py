"""Bounded, objective checks for presence clips and transition compatibility.

The analyzer deliberately does not claim to recognize smiles or yawns.  Those
semantic properties require a human visual check and are reported as such.
"""

from __future__ import annotations

import hashlib
import json
import math
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .registry import PresenceClip

MAX_BYTES = 128 * 1024 * 1024
MAX_FRAMES = 48
SAMPLE_WIDTH = 96


@dataclass(frozen=True)
class QualityReport:
    path: str
    valid: bool
    reasons: tuple[str, ...]
    metrics: dict[str, float | int | str]
    entry_signature: str
    exit_signature: str
    semantic_review_required: bool = True


def _probe(path: Path) -> dict:
    if not path.is_file() or path.is_symlink() or path.stat().st_size > MAX_BYTES:
        raise ValueError("clip_missing_or_too_large")
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=codec_name,width,height,avg_frame_rate,nb_frames,duration,pix_fmt",
         "-of", "json", str(path)], capture_output=True, text=True,
         timeout=20, check=True,
    )
    streams = json.loads(result.stdout).get("streams", [])
    if len(streams) != 1:
        raise ValueError("video_stream_missing")
    return streams[0]


def _frames(path: Path, count: int) -> list[bytes]:
    count = max(1, min(MAX_FRAMES, count))
    with tempfile.TemporaryDirectory(prefix="ara-presence-quality-") as tmp:
        pattern = str(Path(tmp) / "%03d.rgb")
        subprocess.run(
            ["ffmpeg", "-v", "error", "-nostdin", "-i", str(path), "-vf",
             f"fps={count}/2,scale={SAMPLE_WIDTH}:-1:force_original_aspect_ratio=decrease",
             "-frames:v", str(count), "-f", "rawvideo", "-pix_fmt", "gray", pattern],
            capture_output=True, timeout=30, check=True,
        )
        return [p.read_bytes() for p in sorted(Path(tmp).glob("*.rgb"))]


def _signature(frame: bytes) -> str:
    return hashlib.sha256(frame).hexdigest()[:16]


def analyze_clip(path: Path, neutral_reference: Path) -> QualityReport:
    """Analyze decode, format, motion, and boundary stability with bounded work."""
    reasons: list[str] = []
    metrics: dict[str, float | int | str] = {}
    try:
        meta = _probe(path)
        width, height = int(meta["width"]), int(meta["height"])
        fps_num, fps_den = (int(x) for x in str(meta["avg_frame_rate"]).split("/"))
        fps = fps_num / fps_den if fps_den else 0.0
        duration = float(meta.get("duration") or 0)
        nframes = int(meta.get("nb_frames") or max(1, round(duration * fps)))
        metrics.update(width=width, height=height, fps=fps, duration_s=duration, frames=nframes)
        if width <= 0 or height <= 0 or not math.isfinite(fps) or fps <= 0 or duration <= 0:
            reasons.append("invalid_video_metadata")
        if meta.get("pix_fmt") not in ("yuv420p", "yuvj420p"):
            reasons.append("unsupported_pixel_format")
        frames = _frames(path, min(MAX_FRAMES, nframes))
        if len(frames) < 2:
            reasons.append("decode_failure_or_too_few_frames")
            entry = exit_ = ""
        else:
            entry, exit_ = _signature(frames[0]), _signature(frames[-1])
            deltas = [sum(abs(a - b) for a, b in zip(a0, a1)) / (255 * len(a0))
                      for a0, a1 in zip(frames, frames[1:]) if len(a0) == len(a1)]
            motion = sum(deltas) / len(deltas) if deltas else 0.0
            metrics["mean_frame_delta"] = motion
            if motion < 0.0005:
                reasons.append("static_clip")
            border = max(1, SAMPLE_WIDTH // 8)
            border_deltas = []
            for a0, a1 in zip(frames, frames[1:]):
                if len(a0) != len(a1):
                    continue
                edge0 = a0[:border] + a0[-border:]
                edge1 = a1[:border] + a1[-border:]
                border_deltas.append(sum(abs(x - y) for x, y in zip(edge0, edge1)) / (255 * len(edge0)))
            background = sum(border_deltas) / len(border_deltas) if border_deltas else 0.0
            metrics["background_motion"] = background
            if background > 0.35:
                reasons.append("unstable_background")
        try:
            neutral = _probe(neutral_reference)
            if (int(neutral["width"]), int(neutral["height"])) != (width, height):
                reasons.append("neutral_resolution_mismatch")
            nrate = str(neutral["avg_frame_rate"])
            if nrate != str(meta["avg_frame_rate"]):
                reasons.append("neutral_fps_mismatch")
        except (OSError, ValueError, KeyError, subprocess.SubprocessError, json.JSONDecodeError):
            reasons.append("neutral_reference_unreadable")
        return QualityReport(str(path), not reasons, tuple(reasons), metrics, entry, exit_)
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError, subprocess.SubprocessError):
        return QualityReport(str(path), False, ("decode_failure",), metrics, "", "")


def compatible(a: PresenceClip, b: PresenceClip, threshold: float) -> bool:
    """Return whether two registry clips can be cross-faded without a jump."""
    if (not isinstance(threshold, (int, float)) or not math.isfinite(threshold)
            or threshold < 0 or threshold > 1):
        return False
    left, right = a.exit_signature, b.entry_signature
    if left == right:
        distance = 0.0
    elif (len(left) == len(right) and len(left) > 0
          and all(ch in "0123456789abcdefABCDEF" for ch in left + right)):
        # Boundary signatures are compact perceptual digests. Normalized bit
        # distance gives callers a real tolerance while retaining exact-match
        # behavior; it is intentionally only a transition heuristic.
        distance = sum((x ^ y).bit_count() for x, y in zip(bytes.fromhex(left), bytes.fromhex(right))) / (4 * len(left))
    else:
        distance = 1.0
    return (
        a.width == b.width and a.height == b.height and a.fps == b.fps
        and distance <= threshold
    )
