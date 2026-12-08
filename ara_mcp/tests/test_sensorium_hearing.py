from __future__ import annotations

import math
import json
import os
import subprocess
import sys
import time
import wave
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, fields
from pathlib import Path

import numpy as np
import pytest

from ara_mcp.ara_conversation import SensoryEvidence, _turn_text
from ara_mcp.ara_sensorium.adapters.carfac import CarfacAdapter
from ara_mcp.ara_sensorium.adapters.zilany import ZilanyAdapter
from ara_mcp.ara_sensorium.contracts import DecodedMedia, MediaReceipt
from ara_mcp.ara_sensorium.hearing import HearingPipeline


RATE = 16_000
FIXTURE_PATH = Path(__file__).parent / "fixtures/audio/speech_like.json"


def _empty_asr(path):
    return ""


def _must_not_run_asr(path):
    raise AssertionError("silence must skip ASR")


def _text_asr(path):
    return "  Bring the blue folder.  "


def _heard_words_asr(path):
    return "heard words"


def _slow_asr(path):
    time.sleep(20)
    return "invented late speech"


def _failing_asr(path):
    raise RuntimeError("fixture ASR failed")


def _fixture_asr(path):
    recipe = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    with wave.open(path, "rb") as source:
        samples = np.frombuffer(source.readframes(source.getnframes()), dtype="<i2")
    assert np.count_nonzero(samples[: int(RATE * 0.05)]) == 0
    assert np.count_nonzero(samples[int(RATE * 0.1): int(RATE * 0.3)]) > 100
    return {
        "text": recipe["expected_text"],
        "segments": [
            {"start_s": start, "end_s": end, "text": word}
            for (start, end), word in zip(recipe["expected_regions"], recipe["expected_text"].split())
        ],
        "provenance": {"engine": "deterministic_fixture", "timestamps": "segment"},
    }


def _invalid_segments_asr(path):
    return {
        "text": "heard text",
        "segments": [
            {"start_s": 0.4, "end_s": 4.0},
            {"start_s": float("nan"), "end_s": 0.5},
        ],
    }


def _clamped_segments_asr(path):
    return {
        "text": "edge regions",
        "segments": [
            {"start_s": -0.2, "end_s": 0.2},
            {"start_s": 0.6, "end_s": 9.0},
        ],
    }


def _empty_segments_asr(path):
    return {"text": "timing absent", "segments": []}


@dataclass(frozen=True)
class _BlockedASR:
    pid_file: str

    def __call__(self, path):
        child = subprocess.Popen(["sleep", "20"])
        Path(self.pid_file).write_text(f"{os.getpid()} {child.pid}", encoding="ascii")
        time.sleep(20)
        return "late invented speech"


@dataclass(frozen=True)
class _IgnoringTermDescendantASR:
    pid_file: str
    ready_file: str
    mode: str

    def __call__(self, path):
        code = (
            "import os,signal,time,pathlib;"
            "signal.signal(signal.SIGTERM, signal.SIG_IGN);"
            f"pathlib.Path({self.ready_file!r}).write_text(str(os.getpid()));"
            "time.sleep(20)"
        )
        child = subprocess.Popen([sys.executable, "-c", code])
        ready = Path(self.ready_file)
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and not ready.exists():
            time.sleep(0.005)
        if not ready.exists():
            raise RuntimeError("descendant did not become ready")
        Path(self.pid_file).write_text(f"{os.getpid()} {child.pid}", encoding="ascii")
        if self.mode == "success":
            return "contained success"
        if self.mode == "error":
            raise RuntimeError("contained error")
        time.sleep(20)
        return "late"


def _waveform(kind: str, seconds: float = 0.5) -> np.ndarray:
    count = int(RATE * seconds)
    t = np.arange(count, dtype=np.float64) / RATE
    if kind == "silence":
        return np.zeros(count, dtype=np.float32)
    if kind == "tone":
        return (0.35 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
    if kind == "chirp":
        phase = 2 * np.pi * (180 * t + 0.5 * (3200 - 180) / seconds * t**2)
        return (0.32 * np.sin(phase)).astype(np.float32)
    if kind == "impulse":
        result = np.zeros(count, dtype=np.float32)
        result[:: max(1, RATE // 10)] = 0.9
        return result
    raise AssertionError(kind)


def _decoded(tmp_path: Path, kind: str, seconds: float = 0.5) -> DecodedMedia:
    samples = _waveform(kind, seconds)
    audio_path = tmp_path / f"{kind}.wav"
    with wave.open(str(audio_path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(RATE)
        output.writeframes((np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes())
    receipt = MediaReceipt(
        sha256="a" * 64, mime="audio/wav", source="uploaded", filename=audio_path.name,
        kind="audio", size=audio_path.stat().st_size, duration_s=seconds,
        has_audio=True, container="wav", codecs=("pcm_s16le",),
    )
    return DecodedMedia("audio", seconds, audio_path, (), receipt)


def _spoken_decoded(tmp_path: Path) -> tuple[DecodedMedia, dict]:
    recipe = json.loads(
        FIXTURE_PATH.read_text(encoding="utf-8")
    )
    rate = recipe["sample_rate_hz"]
    duration = recipe["duration_s"]
    signal = np.zeros(int(rate * duration), dtype=np.float64)
    for syllable in recipe["syllables"]:
        start = int(syllable["start_s"] * rate)
        end = int(syllable["end_s"] * rate)
        t = np.arange(end - start, dtype=np.float64) / rate
        envelope = np.sin(np.pi * np.arange(end - start) / max(1, end - start - 1)) ** 2
        voiced = 0.08 * np.sin(2 * np.pi * syllable["fundamental_hz"] * t)
        formants = sum(0.06 * np.sin(2 * np.pi * frequency * t) for frequency in syllable["formants_hz"])
        signal[start:end] = envelope * (voiced + formants)
    path = tmp_path / "speech-like.wav"
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(rate)
        output.writeframes((np.clip(signal, -1, 1) * 32767).astype("<i2").tobytes())
    receipt = MediaReceipt(
        sha256="b" * 64, mime="audio/wav", source="uploaded", filename=path.name,
        kind="audio", size=path.stat().st_size, duration_s=duration,
        has_audio=True, container="wav", codecs=("pcm_s16le",),
    )
    return DecodedMedia("audio", duration, path, (), receipt), recipe


class _Unavailable:
    def __init__(self, name: str):
        self.name = name

    def observe(self, waveform, sample_rate, workdir):
        from ara_mcp.ara_sensorium.hearing import AdapterObservation
        return AdapterObservation({}, {"engine": self.name, "available": False}, (), f"{self.name}_unavailable")


def _pipeline(*, transcriber=_empty_asr, asr_timeout_s: float = 0.2):
    return HearingPipeline(
        carfac=_Unavailable("carfac"), nerve=_Unavailable("auditory_nerve"),
        transcriber=transcriber, asr_timeout_s=asr_timeout_s,
    )


def test_silence_is_explicit_low_information_not_speech(tmp_path):
    observation = _pipeline(transcriber=_must_not_run_asr).observe(
        _decoded(tmp_path, "silence"), tmp_path / "work",
    )
    assert observation.transcript == ""
    assert observation.speech_regions == ()
    assert observation.dominant_hz is None
    assert observation.spectral_range_hz is None
    assert observation.onset_density == 0
    assert observation.relative_dynamics["low_information"] is True
    assert observation.calibration == "relative_uncalibrated"
    assert set(observation.provenance["degraded"]) == {"carfac_unavailable", "auditory_nerve_unavailable"}


def test_literal_frequency_and_transient_features(tmp_path):
    tone = _pipeline().observe(_decoded(tmp_path, "tone"), tmp_path / "tone-work")
    chirp = _pipeline().observe(_decoded(tmp_path, "chirp"), tmp_path / "chirp-work")
    impulse = _pipeline().observe(_decoded(tmp_path, "impulse"), tmp_path / "impulse-work")

    assert 435 <= tone.dominant_hz <= 445
    assert tone.spectral_range_hz is not None
    assert 400 <= tone.spectral_range_hz[0] <= 460
    assert 400 <= tone.spectral_range_hz[1] <= 500
    assert chirp.spectral_range_hz is not None
    assert 500 <= chirp.spectral_range_hz[0] <= 1300
    assert 2000 <= chirp.spectral_range_hz[1] <= 3200
    assert chirp.spectral_range_hz[1] - chirp.spectral_range_hz[0] > 1200
    assert impulse.onset_density > tone.onset_density
    assert tone.calibration == chirp.calibration == impulse.calibration == "relative_uncalibrated"


def test_transcript_has_deadline_and_provenance(tmp_path):
    spoken = _pipeline(transcriber=_text_asr).observe(
        _decoded(tmp_path, "tone"), tmp_path / "spoken-work",
    )
    assert spoken.transcript == "Bring the blue folder."
    assert spoken.speech_regions == ()
    assert "speech_timing_unavailable" in spoken.uncertainty
    assert spoken.provenance["asr"]["status"] == "completed"
    assert spoken.provenance["asr"]["deadline_s"] == 0.2

    timed_out = _pipeline(transcriber=_slow_asr, asr_timeout_s=0.03).observe(
        _decoded(tmp_path, "tone"), tmp_path / "timeout-work",
    )
    assert timed_out.transcript == ""
    assert timed_out.speech_regions == ()
    assert timed_out.provenance["asr"]["status"] == "timeout"
    assert "asr_timeout" in timed_out.provenance["degraded"]


def test_timestamped_spoken_fixture_preserves_only_reported_regions(tmp_path):
    decoded, recipe = _spoken_decoded(tmp_path)

    observation = _pipeline(transcriber=_fixture_asr).observe(decoded, tmp_path / "spoken-fixture-work")
    assert observation.transcript == "bring folder"
    assert observation.speech_regions == ((0.08, 0.32), (0.44, 0.72))
    assert "speech_timing_unavailable" not in observation.uncertainty
    assert observation.provenance["asr"]["engine"] == "deterministic_fixture"


def test_invalid_or_unordered_asr_segments_never_become_claimed_regions(tmp_path):
    decoded, _ = _spoken_decoded(tmp_path)
    observation = _pipeline(transcriber=_invalid_segments_asr).observe(
        decoded, tmp_path / "invalid-segments-work",
    )
    assert observation.transcript == "heard text"
    assert observation.speech_regions == ()
    assert "speech_timing_invalid" in observation.uncertainty


def test_finite_ordered_asr_segments_are_clamped_to_recording(tmp_path):
    decoded, _ = _spoken_decoded(tmp_path)
    observation = _pipeline(transcriber=_clamped_segments_asr).observe(
        decoded, tmp_path / "clamped-segments-work",
    )
    assert observation.speech_regions == ((0.0, 0.2), (0.6, 0.8))
    assert "speech_timing_invalid" not in observation.uncertainty


def test_parent_known_group_kills_stalled_asr_and_ffmpeg_descendant(tmp_path):
    decoded, _ = _spoken_decoded(tmp_path)
    pid_file = tmp_path / "asr-pids.txt"

    observation = _pipeline(transcriber=_BlockedASR(str(pid_file)), asr_timeout_s=0.12).observe(
        decoded, tmp_path / "kill-work",
    )
    assert observation.transcript == ""
    assert observation.provenance["asr"]["status"] == "timeout"
    worker_pid, descendant_pid = map(int, pid_file.read_text(encoding="ascii").split())
    deadline = time.monotonic() + 1
    while time.monotonic() < deadline and (
        Path(f"/proc/{worker_pid}").exists() or Path(f"/proc/{descendant_pid}").exists()
    ):
        time.sleep(0.01)
    assert not Path(f"/proc/{worker_pid}").exists()
    assert not Path(f"/proc/{descendant_pid}").exists()


@pytest.mark.parametrize("mode,expected_status", [
    ("success", "completed"),
    ("error", "failed"),
    ("watchdog", "timeout"),
])
def test_teardown_sigkills_term_ignoring_descendant_on_every_path(
    tmp_path, mode, expected_status,
):
    decoded, _ = _spoken_decoded(tmp_path)
    pid_file = tmp_path / f"{mode}-pids.txt"
    ready_file = tmp_path / f"{mode}-ready.txt"
    timeout = 0.15 if mode == "watchdog" else 0.5
    observation = _pipeline(
        transcriber=_IgnoringTermDescendantASR(str(pid_file), str(ready_file), mode),
        asr_timeout_s=timeout,
    ).observe(decoded, tmp_path / f"{mode}-cleanup-work")
    assert observation.provenance["asr"]["status"] == expected_status
    supervisor_pid, descendant_pid = map(int, pid_file.read_text(encoding="ascii").split())
    deadline = time.monotonic() + 1
    while time.monotonic() < deadline and (
        Path(f"/proc/{supervisor_pid}").exists() or Path(f"/proc/{descendant_pid}").exists()
    ):
        time.sleep(0.01)
    assert not Path(f"/proc/{supervisor_pid}").exists()
    assert not Path(f"/proc/{descendant_pid}").exists()


def test_asr_spawn_boundary_is_safe_when_called_from_executor_thread(tmp_path):
    decoded, _ = _spoken_decoded(tmp_path)
    with ThreadPoolExecutor(max_workers=1) as executor:
        observation = executor.submit(
            _pipeline(transcriber=_text_asr).observe, decoded, tmp_path / "threaded-work",
        ).result(timeout=5)
    assert observation.transcript == "Bring the blue folder."
    assert observation.provenance["asr"]["status"] == "completed"


def test_injected_transcriber_must_be_spawn_picklable():
    with pytest.raises(ValueError, match="ASR_TRANSCRIBER_NOT_SPAWN_SAFE"):
        _pipeline(transcriber=lambda path: "unsafe closure")


def test_callable_error_is_contained_and_empty_segments_mean_timing_unavailable(tmp_path):
    decoded, _ = _spoken_decoded(tmp_path)
    failed = _pipeline(transcriber=_failing_asr).observe(decoded, tmp_path / "failed-work")
    assert failed.provenance["asr"]["status"] == "failed"
    assert "asr_unavailable" in failed.provenance["degraded"]

    untimed = _pipeline(transcriber=_empty_segments_asr).observe(decoded, tmp_path / "empty-segments")
    assert untimed.transcript == "timing absent"
    assert untimed.speech_regions == ()
    assert "speech_timing_unavailable" in untimed.uncertainty


def test_compact_evidence_contains_observation_not_arrays_or_paths(tmp_path):
    observation = _pipeline(transcriber=_heard_words_asr).observe(
        _decoded(tmp_path, "tone"), tmp_path / "compact-work",
    )
    evidence = observation.to_sensory_evidence()
    assert isinstance(evidence, SensoryEvidence)
    assert evidence.transcript == "heard words"
    assert evidence.acoustic["dominant_hz"] == observation.dominant_hz
    rendered = _turn_text("What did you hear?", evidence)
    assert "relative_uncalibrated" in rendered
    assert "dominant_hz" in rendered
    assert "ndarray" not in rendered
    assert str(tmp_path) not in rendered
    assert not any(isinstance(value, np.ndarray) for value in evidence.acoustic.values())
    assert len(rendered) < 4500


def test_observation_never_claims_absolute_loudness(tmp_path):
    observation = _pipeline().observe(_decoded(tmp_path, "tone"), tmp_path / "relative-work")
    serialized = repr(observation.to_compact()).lower()
    assert "spl" not in serialized
    assert "db" not in serialized
    assert "absolute" not in serialized
    assert observation.calibration == "relative_uncalibrated"


def test_uncalibrated_zilany_refuses_to_invent_pressure_scale(tmp_path, monkeypatch):
    monkeypatch.delenv("ARA_MIC_PA_PER_UNIT", raising=False)
    result = ZilanyAdapter.discover().observe(_waveform("tone", 0.05), RATE, tmp_path / "nerve")
    assert result.degradation == "auditory_nerve_unavailable"
    assert result.summary == {}
    assert result.provenance["calibration"] == "relative_uncalibrated"
    serialized = repr(result).lower()
    assert "spl" not in serialized and "db" not in serialized


def test_real_local_carfac_writes_finite_10ms_arrays_only_to_workdir(tmp_path):
    adapter = CarfacAdapter.discover()
    if not adapter.available:
        pytest.skip("local CARFAC reference source is not available")
    decoded = _decoded(tmp_path, "tone", 0.12)
    samples = _waveform("tone", 0.12)
    result = adapter.observe(samples, RATE, tmp_path / "carfac-work")
    assert result.degradation is None
    assert result.summary["frame_ms"] == 10
    assert 1 <= result.summary["frames"] <= 12
    assert result.provenance["engine"] == "google_carfac_numpy"
    assert len(result.provenance["source_sha256"]) == 64
    assert result.artifacts
    for artifact in result.artifacts:
        assert artifact.parent == tmp_path / "carfac-work"
        assert artifact.stat().st_mode & 0o777 == 0o600
        with np.load(artifact) as arrays:
            assert arrays.files
            assert all(np.isfinite(arrays[name]).all() for name in arrays.files)
    assert str(tmp_path) not in repr(result.summary)


def test_acoustic_observation_public_shape_is_stable():
    from ara_mcp.ara_sensorium.hearing import AcousticObservation
    assert [field.name for field in fields(AcousticObservation)] == [
        "duration_s", "transcript", "speech_regions", "dominant_hz", "spectral_range_hz",
        "onset_density", "relative_dynamics", "carfac_summary", "nerve_summary",
        "calibration", "uncertainty", "provenance",
    ]
