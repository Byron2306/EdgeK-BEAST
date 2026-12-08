from __future__ import annotations

import math
import time
import wave
from dataclasses import fields
from pathlib import Path

import numpy as np
import pytest

from ara_mcp.ara_conversation import SensoryEvidence, _turn_text
from ara_mcp.ara_sensorium.adapters.carfac import CarfacAdapter
from ara_mcp.ara_sensorium.adapters.zilany import ZilanyAdapter
from ara_mcp.ara_sensorium.contracts import DecodedMedia, MediaReceipt
from ara_mcp.ara_sensorium.hearing import HearingPipeline


RATE = 16_000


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


class _Unavailable:
    def __init__(self, name: str):
        self.name = name

    def observe(self, waveform, sample_rate, workdir):
        from ara_mcp.ara_sensorium.hearing import AdapterObservation
        return AdapterObservation({}, {"engine": self.name, "available": False}, (), f"{self.name}_unavailable")


def _pipeline(*, transcriber=lambda path: "", asr_timeout_s: float = 0.2):
    return HearingPipeline(
        carfac=_Unavailable("carfac"), nerve=_Unavailable("auditory_nerve"),
        transcriber=transcriber, asr_timeout_s=asr_timeout_s,
    )


def test_silence_is_explicit_low_information_not_speech(tmp_path):
    observation = _pipeline(transcriber=lambda path: pytest.fail("silence must skip ASR")).observe(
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
    spoken = _pipeline(transcriber=lambda path: "  Bring the blue folder.  ").observe(
        _decoded(tmp_path, "tone"), tmp_path / "spoken-work",
    )
    assert spoken.transcript == "Bring the blue folder."
    assert spoken.speech_regions == ((0.0, 0.5),)
    assert spoken.provenance["asr"]["status"] == "completed"
    assert spoken.provenance["asr"]["deadline_s"] == 0.2

    timed_out = _pipeline(
        transcriber=lambda path: (time.sleep(0.03) or "invented late speech"), asr_timeout_s=0.001,
    ).observe(_decoded(tmp_path, "tone"), tmp_path / "timeout-work")
    assert timed_out.transcript == ""
    assert timed_out.speech_regions == ()
    assert timed_out.provenance["asr"]["status"] == "timeout"
    assert "asr_timeout" in timed_out.provenance["degraded"]


def test_compact_evidence_contains_observation_not_arrays_or_paths(tmp_path):
    observation = _pipeline(transcriber=lambda path: "heard words").observe(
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
