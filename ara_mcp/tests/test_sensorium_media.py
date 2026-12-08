from __future__ import annotations

import math
import struct
import subprocess
import wave
import zlib
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from ara_mcp.ara_sensorium.contracts import MediaInput
from ara_mcp.ara_sensorium.media import (
    MAX_AUDIO_VIDEO_BYTES,
    MAX_IMAGE_BYTES,
    decode_media,
    validate_attachment_schema,
    validate_media,
)


def _run(*args: str) -> None:
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args],
        check=True,
        capture_output=True,
    )


def _tone_wav(path: Path, duration: float = 0.4, rate: int = 16_000) -> None:
    samples = (np.sin(2 * math.pi * 440 * np.arange(int(duration * rate)) / rate) * 12000).astype("<i2")
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(rate)
        output.writeframes(samples.tobytes())


def _png_with_dimensions(width: int, height: int) -> bytes:
    """A header-only PNG: sufficient to inspect IHDR, impossible to decode."""

    payload = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    chunk = b"IHDR" + payload
    ihdr = struct.pack(">I", len(payload)) + chunk + struct.pack(">I", zlib.crc32(chunk))
    iend_chunk = b"IEND"
    iend = struct.pack(">I", 0) + iend_chunk + struct.pack(">I", zlib.crc32(iend_chunk))
    return b"\x89PNG\r\n\x1a\n" + ihdr + iend


@pytest.fixture(scope="module")
def supported_media(tmp_path_factory):
    root = tmp_path_factory.mktemp("sensorium-formats")
    image = Image.new("RGB", (24, 16), (160, 90, 30))
    files: dict[str, Path] = {}
    for mime, suffix in (("image/jpeg", "jpg"), ("image/png", "png"), ("image/webp", "webp")):
        path = root / f"still.{suffix}"
        image.save(path)
        files[mime] = path

    wav = root / "tone.wav"
    _tone_wav(wav)
    files["audio/wav"] = wav
    for mime, suffix, codec in (
        ("audio/mpeg", "mp3", "libmp3lame"),
        ("audio/ogg", "ogg", "libopus"),
        ("audio/webm", "webm", "libopus"),
    ):
        path = root / f"tone.{suffix}"
        _run("-i", str(wav), "-c:a", codec, path.as_posix())
        files[mime] = path

    mp4 = root / "clip.mp4"
    _run("-f", "lavfi", "-i", "color=c=blue:s=32x24:r=4:d=0.75", "-pix_fmt", "yuv420p", mp4.as_posix())
    files["video/mp4"] = mp4
    webm = root / "clip.webm"
    _run("-f", "lavfi", "-i", "color=c=red:s=32x24:r=4:d=0.75", "-c:v", "libvpx", webm.as_posix())
    files["video/webm"] = webm
    return files


@pytest.mark.parametrize(
    ("mime", "kind"),
    (
        ("image/jpeg", "image"),
        ("image/png", "image"),
        ("image/webp", "image"),
        ("audio/wav", "audio"),
        ("audio/mpeg", "audio"),
        ("audio/ogg", "audio"),
        ("audio/webm", "audio"),
        ("video/mp4", "video"),
        ("video/webm", "video"),
    ),
)
def test_supported_media_is_magic_and_decoder_verified(supported_media, mime, kind):
    path = supported_media[mime]
    receipt = validate_media(MediaInput(path.read_bytes(), mime, "uploaded", path.name))
    assert receipt.kind == kind
    assert receipt.mime == mime
    assert receipt.size == path.stat().st_size
    assert receipt.sha256 in repr(receipt)
    assert "data=" not in repr(receipt)
    assert "data" not in receipt.compact()
    if kind == "image":
        assert receipt.width == 24 and receipt.height == 16
        assert receipt.duration_s == 0
    else:
        assert 0 < receipt.duration_s <= 12


@pytest.mark.parametrize(
    ("actual", "claimed"),
    (("image/jpeg", "image/png"), ("image/png", "image/webp"), ("audio/wav", "audio/ogg"),
     ("audio/ogg", "video/webm"), ("video/mp4", "audio/mpeg"),
     ("audio/webm", "video/webm"), ("video/webm", "audio/webm")),
)
def test_mime_magic_mismatch_is_rejected_before_decode(supported_media, actual, claimed):
    with pytest.raises(ValueError, match="MIME_MAGIC_MISMATCH"):
        validate_media(MediaInput(supported_media[actual].read_bytes(), claimed, "uploaded"))


@pytest.mark.parametrize(
    "media",
    (
        MediaInput(b"", "image/png", "uploaded"),
        MediaInput(b"GIF89a", "image/gif", "uploaded"),
        MediaInput(b"\x89PNG\r\n\x1a\nnot a png", "image/png", "uploaded"),
        MediaInput(b"RIFF\x00\x00\x00\x00WAVEnot audio", "audio/wav", "uploaded"),
        MediaInput(b"\x00\x00\x00\x18ftypmp4corrupt", "video/mp4", "uploaded"),
    ),
)
def test_empty_unsupported_and_corrupt_media_are_rejected(media):
    with pytest.raises(ValueError):
        validate_media(media)


def test_size_limits_are_exact_and_kind_specific():
    with pytest.raises(ValueError, match="MEDIA_TOO_LARGE"):
        validate_media(MediaInput(b"\x89PNG\r\n\x1a\n" + b"x" * MAX_IMAGE_BYTES, "image/png", "uploaded"))
    with pytest.raises(ValueError, match="MEDIA_TOO_LARGE"):
        validate_media(MediaInput(b"RIFF" + b"x" * MAX_AUDIO_VIDEO_BYTES, "audio/wav", "uploaded"))


def test_audio_and_video_over_twelve_seconds_are_rejected(tmp_path):
    wav = tmp_path / "long.wav"
    _tone_wav(wav, 12.25, rate=8000)
    with pytest.raises(ValueError, match="MEDIA_DURATION_EXCEEDED"):
        validate_media(MediaInput(wav.read_bytes(), "audio/wav", "recorded"))

    video = tmp_path / "long.mp4"
    _run("-f", "lavfi", "-i", "color=c=black:s=16x16:r=1:d=12.25", "-pix_fmt", "yuv420p", video.as_posix())
    with pytest.raises(ValueError, match="MEDIA_DURATION_EXCEEDED"):
        validate_media(MediaInput(video.read_bytes(), "video/mp4", "uploaded"))


def test_still_dimensions_are_bounded_before_rgb_decode(tmp_path):
    acceptable = tmp_path / "acceptable.png"
    Image.new("RGB", (4096, 8), "white").save(acceptable)
    receipt = validate_media(MediaInput(acceptable.read_bytes(), "image/png", "uploaded"))
    decoded = decode_media(receipt, tmp_path / "decoded")
    assert decoded.kind == "image"
    assert decoded.audio_path is None
    assert len(decoded.frames) == 1
    assert decoded.frames[0].timestamp_s == 0
    assert decoded.frames[0].rgb.shape == (4, 2048, 3)

    too_wide = tmp_path / "too-wide.png"
    Image.new("RGB", (8193, 1), "white").save(too_wide)
    with pytest.raises(ValueError, match="IMAGE_DIMENSIONS_EXCEEDED"):
        validate_media(MediaInput(too_wide.read_bytes(), "image/png", "uploaded"))


def test_pixel_bomb_is_rejected_from_header_before_pixel_decode(monkeypatch):
    media = MediaInput(_png_with_dimensions(6000, 6000), "image/png", "uploaded")

    def forbidden_load(*_args, **_kwargs):
        raise AssertionError("pixel decode must not be reached")

    monkeypatch.setattr(Image.Image, "load", forbidden_load)
    with pytest.raises(ValueError, match="IMAGE_DIMENSIONS_EXCEEDED"):
        validate_media(media)


def test_audio_decodes_to_mono_16khz_pcm(supported_media, tmp_path):
    receipt = validate_media(MediaInput(supported_media["audio/ogg"].read_bytes(), "audio/ogg", "recorded"))
    decoded = decode_media(receipt, tmp_path)
    assert decoded.kind == "audio" and decoded.frames == ()
    assert decoded.audio_path and decoded.audio_path.parent == tmp_path
    with wave.open(str(decoded.audio_path), "rb") as audio:
        assert audio.getnchannels() == 1
        assert audio.getframerate() == 16_000
        assert audio.getsampwidth() == 2


def test_video_decoding_is_bounded_and_keeps_late_frame(supported_media, tmp_path):
    receipt = validate_media(MediaInput(supported_media["video/mp4"].read_bytes(), "video/mp4", "uploaded"))
    decoded = decode_media(receipt, tmp_path)
    assert decoded.kind == "video"
    assert decoded.audio_path is None
    assert 1 <= len(decoded.frames) <= 25
    assert decoded.frames[0].timestamp_s == 0
    assert decoded.frames[-1].timestamp_s <= decoded.duration_s
    assert all(frame.rgb.ndim == 3 and frame.rgb.shape[2] == 3 for frame in decoded.frames)


def test_one_attachment_schema_accepts_zero_or_one_and_rejects_two(supported_media):
    image = MediaInput(supported_media["image/png"].read_bytes(), "image/png", "uploaded")
    audio = MediaInput(supported_media["audio/wav"].read_bytes(), "audio/wav", "recorded")
    assert validate_attachment_schema(()) is None
    assert validate_attachment_schema((image,)) is image
    with pytest.raises(ValueError, match="ONE_ATTACHMENT_ONLY"):
        validate_attachment_schema((image, audio))
    with pytest.raises(ValueError, match="INVALID_ATTACHMENT_SCHEMA"):
        validate_attachment_schema((object(),))


@pytest.mark.parametrize(
    "changes",
    (
        {"kind": "video"},
        {"mime": "image/png"},
        {"duration_s": 11.0},
        {"has_audio": False},
        {"has_video": True},
        {"width": 123},
        {"height": 456},
        {"codecs": ("aac",)},
        {"frame_rate": 60.0},
    ),
)
def test_decode_rejects_forged_security_metadata(supported_media, tmp_path, changes):
    receipt = validate_media(
        MediaInput(supported_media["audio/ogg"].read_bytes(), "audio/ogg", "recorded")
    )
    with pytest.raises(ValueError, match="INVALID_MEDIA_RECEIPT"):
        decode_media(replace(receipt, **changes), tmp_path / next(iter(changes)))
