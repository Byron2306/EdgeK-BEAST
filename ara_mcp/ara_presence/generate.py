"""Render an unapproved candidate in a new staging directory using local LivePortrait."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
from fractions import Fraction
from pathlib import Path

from .registry import CANONICAL_LOOP_ID, CLIP_ID_PATTERN, PRESENCE_STATES

# Nativitas Arae's sealed manifest identifies the canonical cream portrait.
CANONICAL_PORTRAIT_SHA256 = "1a1dc19541176c8dc8caf8d8750e6eb420cc1bea91a3a65e093fdccc967686a1"
LIVEPORTRAIT_REVISION = "9b294b3d0536135442ea73cb01e6cb3ca7029dd3"
STAGING_ROOT = Path(__file__).resolve().parent / "assets" / "staging"
_WEIGHTS = (
    "insightface/models/buffalo_l/2d106det.onnx",
    "insightface/models/buffalo_l/det_10g.onnx",
    "liveportrait/landmark.onnx",
    "liveportrait/base_models/appearance_feature_extractor.pth",
    "liveportrait/base_models/motion_extractor.pth",
    "liveportrait/base_models/spade_generator.pth",
    "liveportrait/base_models/warping_module.pth",
    "liveportrait/retargeting_models/stitching_retargeting_module.pth",
)


class GenerationError(RuntimeError):
    """A named offline generation failure."""


def _sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _run(command: list[str], *, cwd: Path, env: dict, timeout: int, error: str) -> str:
    try:
        result = subprocess.run(
            command, cwd=cwd, env=env, timeout=timeout, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, errors="replace", check=True,
        )
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr.strip() or exc.stdout.strip())[-2000:]
        raise GenerationError(f"{error} (exit {exc.returncode}): {detail}") from None
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GenerationError(f"{error}: {exc}") from None
    return result.stdout


def _installation() -> tuple[Path, Path, str]:
    local = Path("/data") / Path.home().name / "lilith-local" / "vesper-github-lipsync"
    repo = Path(os.environ.get("ARA_LIVEPORTRAIT_ROOT", local / "LivePortrait")).expanduser().resolve()
    python = Path(os.environ.get(
        "ARA_LIVEPORTRAIT_PYTHON", repo.parent / "liveportrait-py310/bin/python",
    )).expanduser().absolute()
    if not (repo / "inference.py").is_file() or not python.is_file() or not os.access(python, os.X_OK):
        raise GenerationError("liveportrait_unavailable: local checkout or interpreter missing")
    for relative in _WEIGHTS:
        weight = repo / "pretrained_weights" / relative
        if not weight.is_file() or not weight.stat().st_size:
            raise GenerationError(f"liveportrait_unavailable: missing weight {relative}")
    if any(shutil.which(executable) is None for executable in ("ffmpeg", "ffprobe", "git")):
        raise GenerationError("liveportrait_unavailable: ffmpeg, ffprobe, and git are required")

    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0"}
    revision = _run(
        ["git", "rev-parse", "HEAD"], cwd=repo, env=env, timeout=10,
        error="liveportrait_unavailable",
    ).strip()
    checkout_status = _run(
        ["git", "status", "--porcelain", "--untracked-files=normal", "--", "inference.py", "src"],
        cwd=repo, env=env, timeout=10, error="liveportrait_unavailable",
    )
    if revision != LIVEPORTRAIT_REVISION or checkout_status.strip():
        raise GenerationError("liveportrait_unavailable: local engine does not match its clean pinned revision")
    return repo, python, revision


def _staged_output(out: Path, staging_root: Path) -> Path:
    root = staging_root.expanduser().absolute()
    out = out.expanduser().absolute()
    if (root.name != "staging" or ".." in root.parts or out.parent != root
            or not CLIP_ID_PATTERN.fullmatch(out.name) or out.name == CANONICAL_LOOP_ID
            or any(part.is_symlink() for part in (root, *root.parents, out))):
        raise GenerationError("unsafe_staging_output: choose a new clip ID directly under staging")
    if out.exists():
        raise GenerationError(f"staging_output_exists: {out}")
    return out


def _driver(path: Path, repo: Path) -> Path:
    driver = path.expanduser().resolve()
    if driver.suffix.lower() not in {".mp4", ".pkl"} or not driver.is_file():
        raise GenerationError("invalid_presence_driver: expected a local MP4 or installed PKL")
    if driver.suffix.lower() == ".pkl":
        # LivePortrait unpickles its motion templates. Accept only a pinned, tracked example.
        if not driver.is_relative_to(repo / "assets"):
            raise GenerationError("invalid_presence_driver: PKL must be a pinned LivePortrait example")
        relative = str(driver.relative_to(repo))
        env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0"}
        _run(
            ["git", "ls-files", "--error-unmatch", "--", relative],
            cwd=repo, env=env, timeout=10, error="invalid_presence_driver",
        )
        if _run(
            ["git", "status", "--porcelain", "--", relative],
            cwd=repo, env=env, timeout=10, error="invalid_presence_driver",
        ).strip():
            raise GenerationError("invalid_presence_driver: local PKL differs from the pinned example")
    return driver


def _offline_env(work: Path, repo: Path, python: Path) -> dict:
    # Preserve the virtualenv location; resolving its interpreter symlink loses it.
    compat = repo.parent / "cuda-compat/liveportrait-cu118/lib"
    libraries = [p for p in (compat, *sorted(python.parent.parent.glob(
        "lib/python*/site-packages/nvidia/*/lib",
    ))) if p.is_dir()]
    return {
        **os.environ,
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "XDG_CACHE_HOME": str(work / "cache"),
        "HF_HOME": str(work / "huggingface"),
        "TORCH_HOME": str(work / "torch"),
        "CUDA_CACHE_PATH": str(work / "cuda"),
        "MPLCONFIGDIR": str(work / "matplotlib"),
        "TMPDIR": str(work),
        "LD_LIBRARY_PATH": os.pathsep.join(filter(None, (
            *(str(p) for p in libraries), os.environ.get("LD_LIBRARY_PATH"),
        ))),
    }


def _frame_metadata(path: Path, env: dict) -> tuple[float, dict]:
    output = _run(
        ["ffprobe", "-v", "error", "-count_frames", "-show_entries",
         "stream=codec_type,codec_name,width,height,avg_frame_rate,nb_read_frames,pix_fmt,duration",
         "-of", "json", str(path)],
        cwd=path.parent, env=env, timeout=60, error="presence_probe_failed",
    )
    try:
        streams = json.loads(output)["streams"]
        (video,) = streams
        fps = Fraction(video["avg_frame_rate"])
        duration = float(video["duration"])
        frames = {
            "count": int(video["nb_read_frames"]),
            "width": int(video["width"]),
            "height": int(video["height"]),
            "fps": float(fps),
            "codec": video["codec_name"],
            "pixel_format": video["pix_fmt"],
        }
        if (video["codec_type"] != "video" or frames["codec"] != "h264"
                or frames["pixel_format"] != "yuv420p" or fps != 25
                or not math.isfinite(duration) or duration <= 0
                or min(frames["count"], frames["width"], frames["height"]) <= 0):
            raise ValueError("invalid frame metadata")
    except (KeyError, TypeError, ValueError, ZeroDivisionError) as exc:
        raise GenerationError(f"presence_probe_failed: {exc}") from None
    return duration, frames


def _prepare_driver(driver: Path, work: Path, env: dict) -> tuple[Path, str, list[str] | None]:
    copied = work / f"driver-input{driver.suffix.lower()}"
    shutil.copyfile(driver, copied)
    driver_hash = _sha256(copied)
    if copied.suffix == ".pkl":
        prepared = copied.rename(work / "driver.pkl")
        return prepared, driver_hash, None

    prepared = work / "driver.mp4"
    command = [
        "ffmpeg", "-nostdin", "-v", "error", "-xerror", "-protocol_whitelist", "file,pipe",
        "-f", "mov", "-i", str(copied), "-map", "0:v:0", "-an", "-sn", "-dn",
        "-vf", "fps=25,pad=ceil(iw/2)*2:ceil(ih/2)*2", "-c:v", "libx264",
        "-pix_fmt", "yuv420p", str(prepared),
    ]
    _run(command, cwd=work, env=env, timeout=120, error="invalid_presence_driver")
    return prepared, driver_hash, command


def generate_candidate(
    portrait: Path, driver: Path, state: str, out: Path, *, staging_root: Path | None = None,
) -> Path:
    """Write clip.mp4 and receipt.json to a new private candidate directory."""
    if state not in PRESENCE_STATES:
        raise GenerationError(f"unknown_presence_state: {state}")
    out = _staged_output(out, staging_root if staging_root is not None else STAGING_ROOT)
    repo, python, revision = _installation()
    driver = _driver(driver, repo)
    portrait = portrait.expanduser().resolve()
    if not portrait.is_file() or _sha256(portrait) != CANONICAL_PORTRAIT_SHA256:
        raise GenerationError("canonical_portrait_hash_mismatch")
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        out.mkdir(mode=0o700)
    except FileExistsError:
        raise GenerationError(f"staging_output_exists: {out}") from None

    try:
        with tempfile.TemporaryDirectory(prefix=".render-", dir=out) as temp:
            work = Path(temp)
            env = _offline_env(work, repo, python)
            original = work / "portrait.jpg"
            shutil.copyfile(portrait, original)
            portrait_hash = _sha256(original)
            if portrait_hash != CANONICAL_PORTRAIT_SHA256:
                raise GenerationError("canonical_portrait_hash_mismatch")
            staged_driver, driver_hash, driver_command = _prepare_driver(driver, work, env)
            prepared_driver_hash = _sha256(staged_driver)

            # Match the existing cream loop's framing using a private derivative.
            source = work / "cream.png"
            portrait_command = [
                "ffmpeg", "-nostdin", "-v", "error", "-i", str(original), "-frames:v", "1",
                "-vf", "crop=709:1064:0:236:exact=1", "-threads", "1", str(source),
            ]
            _run(portrait_command, cwd=work, env=env, timeout=30, error="presence_portrait_crop_failed")
            raw = work / "raw"
            raw.mkdir()
            command = [
                str(python), "-B", str(repo / "inference.py"),
                "-s", str(source), "-d", str(staged_driver), "-o", str(raw),
                "--driving-multiplier", "0.75",
            ]
            start = time.monotonic()
            _run(command, cwd=work, env=env, timeout=600, error="liveportrait_render_failed")
            elapsed = time.monotonic() - start

            video = work / "clip.mp4"
            encode_command = [
                "ffmpeg", "-nostdin", "-v", "error", "-xerror",
                "-i", str(raw / "cream--driver.mp4"), "-map", "0:v:0", "-an", "-sn", "-dn",
                "-vf", "fps=25,pad=ceil(iw/2)*2:ceil(ih/2)*2", "-c:v", "libx264",
                "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(video),
            ]
            _run(encode_command, cwd=work, env=env, timeout=120, error="presence_encode_failed")
            duration, frames = _frame_metadata(video, env)
            receipt = {
                "engine": "LivePortrait",
                "engine_revision": revision,
                "state": state,
                "approved": False,
                "portrait": str(portrait),
                "portrait_sha256": portrait_hash,
                "prepared_portrait_sha256": _sha256(source),
                "driver": str(driver),
                "driver_sha256": driver_hash,
                "prepared_driver_sha256": prepared_driver_hash,
                "output_sha256": _sha256(video),
                "portrait_command": portrait_command,
                "driver_command": driver_command,
                "command": command,
                "encode_command": encode_command,
                "duration_s": duration,
                "render_elapsed_s": elapsed,
                "frames": frames,
            }
            temporary_receipt = work / "receipt.json"
            temporary_receipt.write_text(
                json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8",
            )
            video.rename(out / "clip.mp4")
            receipt_path = temporary_receipt.rename(out / "receipt.json")
    except BaseException:
        shutil.rmtree(out)
        raise
    return receipt_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="Set ARA_LIVEPORTRAIT_ROOT and ARA_LIVEPORTRAIT_PYTHON for a relocated installation.",
    )
    parser.add_argument("--portrait", required=True, type=Path, help="canonical cream portrait")
    parser.add_argument("--driver", required=True, type=Path, help="local MP4 or pinned LivePortrait PKL")
    parser.add_argument("--state", required=True, choices=sorted(PRESENCE_STATES))
    parser.add_argument("--out", required=True, type=Path, help="new clip directory inside staging")
    parser.add_argument(
        "--staging-root", type=Path, default=STAGING_ROOT, help="staging directory, named 'staging'",
    )
    args = parser.parse_args(argv)
    try:
        receipt = generate_candidate(
            args.portrait, args.driver, args.state, args.out, staging_root=args.staging_root,
        )
    except (GenerationError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(receipt)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
