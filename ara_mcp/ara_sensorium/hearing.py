"""Bounded advanced acoustic observations for decoded 16 kHz media."""

from __future__ import annotations

import math
import queue
import threading
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping

import numpy as np

from .adapters.carfac import CarfacAdapter
from .adapters.zilany import ZilanyAdapter
from .contracts import DecodedMedia


@dataclass(frozen=True)
class AdapterObservation:
    summary: Mapping[str, object]
    provenance: Mapping[str, object]
    artifacts: tuple[Path, ...]
    degradation: str | None = None


@dataclass(frozen=True)
class AcousticObservation:
    duration_s: float
    transcript: str
    speech_regions: tuple[tuple[float, float], ...]
    dominant_hz: float | None
    spectral_range_hz: tuple[float, float] | None
    onset_density: float
    relative_dynamics: Mapping[str, object]
    carfac_summary: Mapping[str, object]
    nerve_summary: Mapping[str, object]
    calibration: str
    uncertainty: tuple[str, ...]
    provenance: Mapping[str, object]

    def to_compact(self) -> Mapping[str, object]:
        """Return JSON-safe prompt evidence without arrays, paths, or SPL."""

        return {
            "duration_s": round(self.duration_s, 3),
            "calibration": self.calibration,
            "dominant_hz": self.dominant_hz,
            "spectral_range_hz": self.spectral_range_hz,
            "onset_density": self.onset_density,
            "relative_dynamics": dict(self.relative_dynamics),
            "carfac_summary": dict(self.carfac_summary),
            "nerve_summary": dict(self.nerve_summary),
            "speech_regions": self.speech_regions,
            "uncertainty": self.uncertainty,
            "provenance": dict(self.provenance),
        }

    def to_sensory_evidence(self):
        from ara_mcp.ara_conversation import SensoryEvidence

        return SensoryEvidence(transcript=self.transcript, acoustic=self.to_compact())


def _read_pcm(path: Path) -> tuple[np.ndarray, int]:
    try:
        with wave.open(str(path), "rb") as source:
            channels = source.getnchannels()
            width = source.getsampwidth()
            rate = source.getframerate()
            frames = source.readframes(source.getnframes())
    except (OSError, wave.Error) as exc:
        raise ValueError("INVALID_DECODED_AUDIO") from exc
    if channels != 1 or width != 2 or rate != 16_000:
        raise ValueError("INVALID_DECODED_AUDIO")
    samples = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
    if samples.size == 0 or not np.isfinite(samples).all():
        raise ValueError("INVALID_DECODED_AUDIO")
    return samples, rate


def _frames(signal: np.ndarray, size: int) -> np.ndarray:
    count = int(math.ceil(signal.size / size))
    padded = np.pad(signal, (0, count * size - signal.size))
    return padded.reshape(count, size)


def _basic_features(signal: np.ndarray, rate: int) -> tuple[
    float | None, tuple[float, float] | None, float, Mapping[str, object], bool
]:
    duration = signal.size / rate
    rms = float(np.sqrt(np.mean(np.square(signal), dtype=np.float64)))
    peak = float(np.max(np.abs(signal)))
    low_information = rms < 1e-4 and peak < 5e-4
    frame_rms = np.sqrt(np.mean(np.square(_frames(signal, max(1, rate // 100))), axis=1))
    changes = np.diff(frame_rms, prepend=frame_rms[0])
    threshold = max(0.02, float(np.percentile(np.abs(changes), 75)) * 1.5)
    onset_density = 0.0 if low_information else float(np.count_nonzero(changes > threshold) / duration)
    dynamics = {
        "low_information": low_information,
        "rms_relative": round(rms, 6),
        "peak_relative": round(peak, 6),
        "crest_factor_relative": round(peak / max(rms, 1e-12), 4),
        "frame_rms_p10": round(float(np.percentile(frame_rms, 10)), 6),
        "frame_rms_p90": round(float(np.percentile(frame_rms, 90)), 6),
    }
    if low_information:
        return None, None, 0.0, dynamics, True
    windowed = signal.astype(np.float64) * np.hanning(signal.size)
    power = np.square(np.abs(np.fft.rfft(windowed)))
    frequencies = np.fft.rfftfreq(signal.size, 1 / rate)
    power[0] = 0
    total = float(np.sum(power))
    if total <= 0 or not math.isfinite(total):
        return None, None, round(onset_density, 3), dynamics, True
    dominant = float(frequencies[int(np.argmax(power))])
    cumulative = np.cumsum(power) / total
    low = float(frequencies[min(int(np.searchsorted(cumulative, 0.05)), frequencies.size - 1)])
    high = float(frequencies[min(int(np.searchsorted(cumulative, 0.95)), frequencies.size - 1)])
    return round(dominant, 2), (round(low, 2), round(high, 2)), round(onset_density, 3), dynamics, False


def _bounded_transcript(value: object) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:2000]


class HearingPipeline:
    def __init__(
        self,
        *,
        carfac=None,
        nerve=None,
        transcriber: Callable[[str], str] | None = None,
        asr_timeout_s: float = 45.0,
    ):
        if not math.isfinite(asr_timeout_s) or asr_timeout_s <= 0 or asr_timeout_s > 45:
            raise ValueError("INVALID_ASR_TIMEOUT")
        self.carfac = carfac if carfac is not None else CarfacAdapter.discover()
        self.nerve = nerve if nerve is not None else ZilanyAdapter.discover()
        if transcriber is None:
            from ara_mcp.ara_common import transcribe

            transcriber = transcribe
        self.transcriber = transcriber
        self.asr_timeout_s = asr_timeout_s

    def _transcribe(self, path: Path) -> tuple[str, Mapping[str, object], str | None]:
        results: queue.Queue[tuple[str, object]] = queue.Queue(maxsize=1)

        def invoke() -> None:
            try:
                results.put(("completed", self.transcriber(str(path))), block=False)
            except Exception as exc:  # isolated optional model boundary
                results.put(("failed", exc), block=False)

        worker = threading.Thread(target=invoke, name="ara-asr", daemon=True)
        worker.start()
        worker.join(self.asr_timeout_s)
        if worker.is_alive():
            return "", {"status": "timeout", "deadline_s": self.asr_timeout_s}, "asr_timeout"
        status, value = results.get_nowait()
        if status == "failed":
            return "", {
                "status": "failed", "deadline_s": self.asr_timeout_s,
                "error": type(value).__name__,
            }, "asr_unavailable"
        return _bounded_transcript(value), {
            "status": "completed", "deadline_s": self.asr_timeout_s,
            "engine": getattr(self.transcriber, "__name__", type(self.transcriber).__name__),
        }, None

    def observe(self, decoded: DecodedMedia, workdir: Path) -> AcousticObservation:
        if not isinstance(decoded, DecodedMedia) or decoded.audio_path is None:
            raise ValueError("AUDIO_REQUIRED")
        signal, rate = _read_pcm(decoded.audio_path)
        if signal.size > rate * 12 or abs(signal.size / rate - decoded.duration_s) > 0.1:
            raise ValueError("INVALID_DECODED_AUDIO")
        dominant, spectral, onset, dynamics, low_information = _basic_features(signal, rate)
        carfac = self.carfac.observe(signal, rate, Path(workdir) / "carfac")
        nerve = self.nerve.observe(signal, rate, Path(workdir) / "auditory-nerve")
        degraded = [item for item in (carfac.degradation, nerve.degradation) if item]
        if low_information:
            transcript = ""
            asr = {"status": "skipped_low_information", "deadline_s": self.asr_timeout_s}
            asr_degradation = None
        else:
            transcript, asr, asr_degradation = self._transcribe(decoded.audio_path)
        if asr_degradation:
            degraded.append(asr_degradation)
        speech_regions = ((0.0, round(signal.size / rate, 3)),) if transcript else ()
        uncertainty = ("low_information",) if low_information else (() if transcript else ("speech_unconfirmed",))
        provenance = {
            "audio_sha256": decoded.receipt.sha256,
            "sample_rate_hz": rate,
            "analysis_frame_ms": 10,
            "asr": asr,
            "carfac": dict(carfac.provenance),
            "auditory_nerve": dict(nerve.provenance),
            "degraded": tuple(dict.fromkeys(degraded)),
        }
        return AcousticObservation(
            round(signal.size / rate, 3), transcript, speech_regions, dominant, spectral, onset,
            dynamics, dict(carfac.summary), dict(nerve.summary), "relative_uncalibrated",
            uncertainty, provenance,
        )
