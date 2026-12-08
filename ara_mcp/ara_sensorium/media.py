"""Strict validation and bounded decoding for one multimodal attachment."""

from __future__ import annotations

import hashlib
import io
import json
import math
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Iterable

import numpy as np
from PIL import Image, UnidentifiedImageError

from .contracts import DecodedFrame, DecodedMedia, MediaInput, MediaReceipt


MAX_IMAGE_BYTES = 12 * 1024 * 1024
MAX_AUDIO_VIDEO_BYTES = 16 * 1024 * 1024
MAX_DURATION_S = 12.0
MAX_IMAGE_DIMENSION = 8192
MAX_IMAGE_PIXELS = 32 * 1024 * 1024
MAX_DECODED_DIMENSION = 2048
MAX_VIDEO_FRAMES = 25
_COMMAND_TIMEOUT_S = 20

_SOURCES = frozenset({"live_capture", "uploaded", "recorded"})
_IMAGE_MIMES = frozenset({"image/jpeg", "image/png", "image/webp"})
_AUDIO_MIMES = frozenset({"audio/wav", "audio/mpeg", "audio/ogg", "audio/webm"})
_VIDEO_MIMES = frozenset({"video/mp4", "video/webm"})
_MIMES = _IMAGE_MIMES | _AUDIO_MIMES | _VIDEO_MIMES
_EXTENSION = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "audio/wav": ".wav",
    "audio/mpeg": ".mp3",
    "audio/ogg": ".ogg",
    "audio/webm": ".webm",
    "video/mp4": ".mp4",
    "video/webm": ".webm",
}
_FORMAT_ALLOWLIST = {
    "audio/wav": frozenset({"wav"}),
    "audio/mpeg": frozenset({"mp3"}),
    "audio/ogg": frozenset({"ogg"}),
    "audio/webm": frozenset({"matroska", "webm"}),
    "video/mp4": frozenset({"mov", "mp4", "m4a", "3gp", "3g2", "mj2"}),
    "video/webm": frozenset({"matroska", "webm"}),
}
_AUDIO_CODECS = frozenset({
    "aac", "flac", "mp3", "opus", "pcm_f32le", "pcm_s16le", "pcm_s24le",
    "pcm_s32le", "pcm_u8", "vorbis",
})
_VIDEO_CODECS = frozenset({"av1", "h264", "hevc", "mjpeg", "vp8", "vp9"})


def validate_attachment_schema(attachments: Iterable[MediaInput]) -> MediaInput | None:
    """Accept zero or one typed attachment and reject every other shape."""

    if isinstance(attachments, (bytes, bytearray, str)):
        raise ValueError("INVALID_ATTACHMENT_SCHEMA")
    try:
        values = tuple(attachments)
    except TypeError as exc:
        raise ValueError("INVALID_ATTACHMENT_SCHEMA") from exc
    if len(values) > 1:
        raise ValueError("ONE_ATTACHMENT_ONLY")
    if not values:
        return None
    if not isinstance(values[0], MediaInput):
        raise ValueError("INVALID_ATTACHMENT_SCHEMA")
    return values[0]


def _matches_magic(mime: str, data: bytes) -> bool:
    if mime == "image/jpeg":
        return data.startswith(b"\xff\xd8\xff")
    if mime == "image/png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if mime == "image/webp":
        return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    if mime == "audio/wav":
        return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WAVE"
    if mime == "audio/mpeg":
        return data.startswith(b"ID3") or (len(data) > 1 and data[0] == 0xFF and data[1] & 0xE0 == 0xE0)
    if mime == "audio/ogg":
        return data.startswith(b"OggS")
    if mime in {"audio/webm", "video/webm"}:
        return data.startswith(b"\x1aE\xdf\xa3")
    if mime == "video/mp4":
        return len(data) >= 12 and data[4:8] == b"ftyp"
    return False


def _run(command: list[str], *, error: str) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(
            command,
            check=True,
            capture_output=True,
            timeout=_COMMAND_TIMEOUT_S,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(error) from exc


def _probe(data: bytes, mime: str) -> dict:
    suffix = _EXTENSION[mime]
    path = ""
    try:
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
            path = handle.name
        result = _run(
            [
                "ffprobe", "-v", "error", "-show_entries",
                "format=format_name,duration:stream=codec_type,codec_name,width,height,duration,avg_frame_rate",
                "-of", "json", path,
            ],
            error="CORRUPT_MEDIA",
        )
        try:
            payload = json.loads(result.stdout)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("CORRUPT_MEDIA") from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("streams"), list):
            raise ValueError("CORRUPT_MEDIA")
        return payload
    finally:
        if path:
            Path(path).unlink(missing_ok=True)


def _duration(probe: dict) -> float:
    candidates = [probe.get("format", {}).get("duration")]
    candidates.extend(stream.get("duration") for stream in probe.get("streams", []))
    values: list[float] = []
    for value in candidates:
        try:
            parsed = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(parsed) and parsed >= 0:
            values.append(parsed)
    if not values:
        raise ValueError("CORRUPT_MEDIA")
    return max(values)


def _validate_image(media: MediaInput, digest: str) -> MediaReceipt:
    try:
        with Image.open(io.BytesIO(media.data)) as candidate:
            actual = (candidate.format or "").upper()
            expected = {"image/jpeg": "JPEG", "image/png": "PNG", "image/webp": "WEBP"}[media.mime]
            if actual != expected:
                raise ValueError("MIME_MAGIC_MISMATCH")
            width, height = candidate.size
            # Reject hostile compressed dimensions before verify() or load()
            # can allocate the decoded pixel surface.
            if width < 1 or height < 1 or width > MAX_IMAGE_DIMENSION or height > MAX_IMAGE_DIMENSION:
                raise ValueError("IMAGE_DIMENSIONS_EXCEEDED")
            if width * height > MAX_IMAGE_PIXELS:
                raise ValueError("IMAGE_DIMENSIONS_EXCEEDED")
            candidate.verify()
        with Image.open(io.BytesIO(media.data)) as decoded:
            decoded.load()
    except ValueError:
        raise
    except (Image.DecompressionBombError, OSError, UnidentifiedImageError) as exc:
        raise ValueError("CORRUPT_MEDIA") from exc
    return MediaReceipt(
        sha256=digest, mime=media.mime, source=media.source, filename=media.filename,
        kind="image", size=len(media.data), duration_s=0.0, width=width, height=height,
        _data=media.data,
    )


def _validate_av(media: MediaInput, digest: str) -> MediaReceipt:
    probe = _probe(media.data, media.mime)
    streams = [stream for stream in probe["streams"] if isinstance(stream, dict)]
    audio = [stream for stream in streams if stream.get("codec_type") == "audio"]
    video = [stream for stream in streams if stream.get("codec_type") == "video"]
    expected_kind = "audio" if media.mime in _AUDIO_MIMES else "video"
    if expected_kind == "audio" and (not audio or video):
        raise ValueError("MIME_MAGIC_MISMATCH")
    if expected_kind == "video" and not video:
        raise ValueError("MIME_MAGIC_MISMATCH")
    formats = set(str(probe.get("format", {}).get("format_name", "")).split(","))
    if not formats & _FORMAT_ALLOWLIST[media.mime]:
        raise ValueError("MIME_MAGIC_MISMATCH")
    codecs = tuple(sorted({str(stream.get("codec_name", "")) for stream in audio + video}))
    if any(stream.get("codec_name") not in _AUDIO_CODECS for stream in audio):
        raise ValueError("UNSUPPORTED_MEDIA_CODEC")
    if any(stream.get("codec_name") not in _VIDEO_CODECS for stream in video):
        raise ValueError("UNSUPPORTED_MEDIA_CODEC")
    duration = _duration(probe)
    if duration <= 0:
        raise ValueError("CORRUPT_MEDIA")
    if duration > MAX_DURATION_S + 1e-6:
        raise ValueError("MEDIA_DURATION_EXCEEDED")
    width = max((int(stream.get("width") or 0) for stream in video), default=0) or None
    height = max((int(stream.get("height") or 0) for stream in video), default=0) or None
    frame_rates: list[float] = []
    for stream in video:
        numerator, separator, denominator = str(stream.get("avg_frame_rate") or "").partition("/")
        try:
            rate = float(numerator) / float(denominator) if separator else float(numerator)
        except (TypeError, ValueError, ZeroDivisionError):
            continue
        if math.isfinite(rate) and rate > 0:
            frame_rates.append(rate)
    frame_rate = max(frame_rates, default=None)
    if width and height and (
        width > MAX_IMAGE_DIMENSION or height > MAX_IMAGE_DIMENSION or width * height > MAX_IMAGE_PIXELS
    ):
        raise ValueError("IMAGE_DIMENSIONS_EXCEEDED")
    return MediaReceipt(
        sha256=digest, mime=media.mime, source=media.source, filename=media.filename,
        kind=expected_kind, size=len(media.data), duration_s=duration,
        width=width, height=height, has_audio=bool(audio), has_video=bool(video),
        container=",".join(sorted(formats)), codecs=codecs, frame_rate=frame_rate, _data=media.data,
    )


def validate_media(media: MediaInput) -> MediaReceipt:
    """Validate type, signature, bounds and decoder readability before use."""

    if not isinstance(media, MediaInput) or not isinstance(media.data, bytes):
        raise ValueError("INVALID_MEDIA")
    if not media.data:
        raise ValueError("EMPTY_MEDIA")
    if media.source not in _SOURCES:
        raise ValueError("INVALID_MEDIA_SOURCE")
    if media.mime not in _MIMES:
        raise ValueError("UNSUPPORTED_MEDIA_TYPE")
    limit = MAX_IMAGE_BYTES if media.mime in _IMAGE_MIMES else MAX_AUDIO_VIDEO_BYTES
    if len(media.data) > limit:
        raise ValueError("MEDIA_TOO_LARGE")
    if not _matches_magic(media.mime, media.data):
        raise ValueError("MIME_MAGIC_MISMATCH")
    digest = hashlib.sha256(media.data).hexdigest()
    if media.mime in _IMAGE_MIMES:
        return _validate_image(media, digest)
    return _validate_av(media, digest)


def _safe_workdir(workdir: Path) -> Path:
    result = Path(workdir).absolute()
    for parent in (result, *result.parents):
        if parent.exists() and parent.is_symlink():
            raise ValueError("MEDIA_WORKDIR_UNSAFE")
    result.mkdir(parents=True, exist_ok=True, mode=0o700)
    if result.is_symlink() or not result.is_dir():
        raise ValueError("MEDIA_WORKDIR_UNSAFE")
    return result


def _write_input(receipt: MediaReceipt, workdir: Path) -> Path:
    target = workdir / f"{receipt.sha256}{_EXTENSION[receipt.mime]}"
    if target.exists():
        if target.is_symlink() or hashlib.sha256(target.read_bytes()).hexdigest() != receipt.sha256:
            raise ValueError("MEDIA_PATH_COLLISION")
        return target
    temporary = workdir / f".{receipt.sha256}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        descriptor = os.open(temporary, flags, 0o600)
        with os.fdopen(descriptor, "wb") as output:
            output.write(receipt._data)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return target


def _bounded_rgb(image: Image.Image) -> np.ndarray:
    converted = image.convert("RGB")
    if max(converted.size) > MAX_DECODED_DIMENSION:
        converted.thumbnail((MAX_DECODED_DIMENSION, MAX_DECODED_DIMENSION), Image.Resampling.LANCZOS)
    array = np.asarray(converted, dtype=np.uint8)
    if array.ndim != 3 or array.shape[2] != 3:
        raise ValueError("CORRUPT_MEDIA")
    return np.ascontiguousarray(array)


def _decode_audio(source: Path, target: Path) -> Path:
    temporary = target.with_suffix(".tmp.wav")
    temporary.unlink(missing_ok=True)
    _run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
            "-i", str(source), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
            str(temporary),
        ],
        error="MEDIA_DECODE_FAILED",
    )
    os.replace(temporary, target)
    return target


def _video_frames(source: Path, receipt: MediaReceipt, workdir: Path) -> tuple[DecodedFrame, ...]:
    count = min(MAX_VIDEO_FRAMES, max(1, int(math.ceil(receipt.duration_s * 2)) + 1))
    frame_interval = 1.0 / receipt.frame_rate if receipt.frame_rate else min(0.5, receipt.duration_s / 2)
    end = max(0.0, receipt.duration_s - frame_interval)
    timestamps = np.linspace(0.0, end, count).tolist() if count > 1 else [0.0]
    frames: list[DecodedFrame] = []
    for index, timestamp in enumerate(timestamps):
        target = workdir / f"frame-{index:02d}.png"
        _run(
            [
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                "-ss", f"{timestamp:.6f}", "-i", str(source), "-frames:v", "1",
                "-vf", f"scale='min({MAX_DECODED_DIMENSION},iw)':-2", str(target),
            ],
            error="MEDIA_DECODE_FAILED",
        )
        try:
            with Image.open(target) as image:
                image.load()
                rgb = _bounded_rgb(image)
        except (OSError, UnidentifiedImageError) as exc:
            raise ValueError("MEDIA_DECODE_FAILED") from exc
        frames.append(DecodedFrame(round(float(timestamp), 6), rgb))
    return tuple(frames)


def decode_media(receipt: MediaReceipt, workdir: Path) -> DecodedMedia:
    """Decode already-validated media into bounded request-local artifacts."""

    if not isinstance(receipt, MediaReceipt) or not receipt._data:
        raise ValueError("INVALID_MEDIA_RECEIPT")
    if len(receipt._data) != receipt.size or hashlib.sha256(receipt._data).hexdigest() != receipt.sha256:
        raise ValueError("INVALID_MEDIA_RECEIPT")
    try:
        reconstructed = validate_media(
            MediaInput(receipt._data, receipt.mime, receipt.source, receipt.filename)
        )
    except ValueError as exc:
        raise ValueError("INVALID_MEDIA_RECEIPT") from exc
    # Raw bytes are compare=False; every security-relevant public field is
    # compared here against a fresh decoder/ffprobe validation.
    if receipt != reconstructed:
        raise ValueError("INVALID_MEDIA_RECEIPT")
    receipt = reconstructed
    root = _safe_workdir(workdir)
    if receipt.kind == "image":
        try:
            with Image.open(io.BytesIO(receipt._data)) as image:
                image.load()
                rgb = _bounded_rgb(image)
        except (OSError, UnidentifiedImageError) as exc:
            raise ValueError("MEDIA_DECODE_FAILED") from exc
        return DecodedMedia("image", 0.0, None, (DecodedFrame(0.0, rgb),), receipt)

    source = _write_input(receipt, root)
    audio_path = None
    if receipt.has_audio:
        audio_path = _decode_audio(source, root / "audio-16khz-mono.wav")
    frames: tuple[DecodedFrame, ...] = ()
    if receipt.kind == "video":
        frames = _video_frames(source, receipt, root)
    return DecodedMedia(receipt.kind, receipt.duration_s, audio_path, frames, receipt)
