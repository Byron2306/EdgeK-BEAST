"""Bounded advanced acoustic observations for decoded 16 kHz media."""

from __future__ import annotations

import math
import ctypes
import multiprocessing
import os
import signal
import time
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


class _ASRDeadlineExceeded(Exception):
    pass


def _deadline_signal(signum, frame) -> None:
    raise _ASRDeadlineExceeded("ASR_DEADLINE")


def _set_child_subreaper() -> None:
    """Make an ASR supervisor adopt and reap orphaned ffmpeg descendants."""

    try:
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.prctl(36, 1, 0, 0, 0) != 0:  # PR_SET_CHILD_SUBREAPER
            raise OSError(ctypes.get_errno(), "prctl(PR_SET_CHILD_SUBREAPER)")
    except (AttributeError, OSError) as exc:
        raise RuntimeError("ASR_SUBREAPER_UNAVAILABLE") from exc


def _default_asr(path: str) -> Mapping[str, object]:
    """Timestamp-preserving local Whisper boundary for decoded PCM WAV."""

    from faster_whisper import WhisperModel

    samples, _ = _read_pcm(Path(path))
    model_name = os.environ.get("WHISPER_MODEL", "base")
    model = WhisperModel(model_name, device="cpu", compute_type="int8")
    generated, info = model.transcribe(samples, beam_size=1, vad_filter=True)
    segments = []
    text = []
    for segment in generated:
        content = _bounded_transcript(getattr(segment, "text", ""))
        if content:
            text.append(content)
        segments.append({
            "start_s": float(segment.start), "end_s": float(segment.end), "text": content,
        })
    return {
        "text": " ".join(text),
        "segments": segments,
        "provenance": {
            "engine": "faster_whisper", "model": model_name,
            "language": str(getattr(info, "language", "") or "")[:32],
        },
    }


def _asr_callable_worker(transcriber, path: str, timeout_s: float, connection) -> None:
    try:
        os.setpgid(0, 0)
        connection.send(("ready", os.getpid()))
        signal.signal(signal.SIGALRM, _deadline_signal)
        signal.setitimer(signal.ITIMER_REAL, timeout_s)
        result = transcriber(path)
        signal.setitimer(signal.ITIMER_REAL, 0)
        connection.send(("completed", result))
    except _ASRDeadlineExceeded:
        connection.send(("timeout", None))
    except BaseException as exc:
        try:
            connection.send(("failed", type(exc).__name__))
        except (BrokenPipeError, EOFError, OSError):
            pass
    finally:
        connection.close()


def _terminate_group(process: multiprocessing.Process, group_id: int) -> None:
    try:
        os.killpg(group_id, signal.SIGTERM)
    except ProcessLookupError:
        if process.is_alive():
            process.terminate()
    process.join(0.25)
    if process.is_alive():
        try:
            os.killpg(group_id, signal.SIGKILL)
        except ProcessLookupError:
            process.kill()
        process.join(0.5)


def _reap_adopted_children(timeout_s: float = 0.5) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        reaped = False
        while True:
            try:
                child, _ = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                return
            if child == 0:
                break
            reaped = True
        if not reaped:
            time.sleep(0.01)


def _asr_supervisor(transcriber, path: str, timeout_s: float, connection) -> None:
    worker = None
    worker_group = None
    try:
        os.setsid()
        _set_child_subreaper()
        context = multiprocessing.get_context("fork")
        receiver, sender = context.Pipe(duplex=False)
        worker = context.Process(target=_asr_callable_worker, args=(transcriber, path, timeout_s, sender))
        worker.start()
        sender.close()
        deadline = time.monotonic() + timeout_s
        if not receiver.poll(max(0.0, deadline - time.monotonic())):
            worker_group = worker.pid
            connection.send(("ready", os.getpid(), worker_group))
            _terminate_group(worker, worker_group)
            _reap_adopted_children()
            connection.send(("timeout", None))
            return
        ready = receiver.recv()
        if ready[0] != "ready":
            raise RuntimeError("ASR_WORKER_PROTOCOL")
        worker_group = int(ready[1])
        connection.send(("ready", os.getpid(), worker_group))
        if receiver.poll(max(0.0, deadline - time.monotonic())):
            message = receiver.recv()
        else:
            message = ("timeout", None)
        if message[0] == "timeout":
            _terminate_group(worker, worker_group)
        else:
            worker.join(0.25)
            # A callable must not leave background ffmpeg/processes behind.
            try:
                os.killpg(worker_group, 0)
            except ProcessLookupError:
                pass
            else:
                _terminate_group(worker, worker_group)
        _reap_adopted_children()
        connection.send(message)
    except BaseException as exc:
        if worker is not None and worker_group is not None:
            _terminate_group(worker, worker_group)
            _reap_adopted_children()
        try:
            connection.send(("failed", type(exc).__name__))
        except (BrokenPipeError, EOFError, OSError):
            pass
    finally:
        connection.close()


def _stop_supervisor(process: multiprocessing.Process, supervisor_group: int, worker_group: int | None) -> None:
    if worker_group:
        try:
            os.killpg(worker_group, signal.SIGKILL)
        except ProcessLookupError:
            pass
    _terminate_group(process, supervisor_group)


def _normalize_asr_result(
    value: object, duration_s: float,
) -> tuple[str, tuple[tuple[float, float], ...], Mapping[str, object], str | None]:
    if isinstance(value, str):
        text = _bounded_transcript(value)
        return text, (), {}, "speech_timing_unavailable" if text else None
    if not isinstance(value, Mapping):
        return "", (), {}, "speech_timing_invalid"
    text = _bounded_transcript(value.get("text"))
    raw_provenance = value.get("provenance")
    provenance = {
        str(key)[:48]: str(item)[:120]
        for key, item in (raw_provenance.items() if isinstance(raw_provenance, Mapping) else ())
        if isinstance(key, str) and isinstance(item, (str, int, float, bool))
    }
    if not text:
        return "", (), provenance, None
    raw_segments = value.get("segments")
    if raw_segments is None:
        return text, (), provenance, "speech_timing_unavailable"
    if not isinstance(raw_segments, (list, tuple)) or len(raw_segments) > 32:
        return text, (), provenance, "speech_timing_invalid"
    regions = []
    previous_end = 0.0
    for item in raw_segments:
        if not isinstance(item, Mapping):
            return text, (), provenance, "speech_timing_invalid"
        try:
            start = float(item.get("start_s"))
            end = float(item.get("end_s"))
        except (TypeError, ValueError):
            return text, (), provenance, "speech_timing_invalid"
        if not math.isfinite(start) or not math.isfinite(end):
            return text, (), provenance, "speech_timing_invalid"
        start = min(duration_s, max(0.0, start))
        end = min(duration_s, max(0.0, end))
        if end <= start or start < previous_end:
            return text, (), provenance, "speech_timing_invalid"
        regions.append((round(start, 3), round(end, 3)))
        previous_end = end
    return text, tuple(regions), provenance, None


class HearingPipeline:
    def __init__(
        self,
        *,
        carfac=None,
        nerve=None,
        transcriber: Callable[[str], object] | None = None,
        asr_timeout_s: float = 45.0,
    ):
        if not math.isfinite(asr_timeout_s) or asr_timeout_s <= 0 or asr_timeout_s > 45:
            raise ValueError("INVALID_ASR_TIMEOUT")
        self.carfac = carfac if carfac is not None else CarfacAdapter.discover()
        self.nerve = nerve if nerve is not None else ZilanyAdapter.discover()
        if transcriber is None:
            transcriber = _default_asr
        self.transcriber = transcriber
        self.asr_timeout_s = asr_timeout_s

    def _transcribe(
        self, path: Path, duration_s: float,
    ) -> tuple[str, tuple[tuple[float, float], ...], Mapping[str, object], str | None]:
        context = multiprocessing.get_context("fork")
        receiver, sender = context.Pipe(duplex=False)
        supervisor = context.Process(
            target=_asr_supervisor,
            args=(self.transcriber, str(path), self.asr_timeout_s, sender),
            name="ara-asr-supervisor",
        )
        worker_group = None
        started = False
        try:
            supervisor.start()
            started = True
            sender.close()
            watchdog = time.monotonic() + self.asr_timeout_s + 1.0
            if not receiver.poll(max(0.0, watchdog - time.monotonic())):
                return "", (), {"status": "timeout", "deadline_s": self.asr_timeout_s}, "asr_timeout"
            ready = receiver.recv()
            if len(ready) != 3 or ready[0] != "ready":
                raise RuntimeError("ASR_SUPERVISOR_PROTOCOL")
            worker_group = int(ready[2])
            if not receiver.poll(max(0.0, watchdog - time.monotonic())):
                return "", (), {"status": "timeout", "deadline_s": self.asr_timeout_s}, "asr_timeout"
            status, value = receiver.recv()
            supervisor.join(0.5)
            if status == "timeout":
                return "", (), {"status": "timeout", "deadline_s": self.asr_timeout_s}, "asr_timeout"
            if status == "failed":
                return "", (), {
                    "status": "failed", "deadline_s": self.asr_timeout_s,
                    "error": str(value)[:80],
                }, "asr_unavailable"
            if status != "completed":
                raise RuntimeError("ASR_SUPERVISOR_PROTOCOL")
            text, regions, provenance, timing_uncertainty = _normalize_asr_result(value, duration_s)
            return text, regions, {
                "status": "completed", "deadline_s": self.asr_timeout_s,
                "engine": provenance.get(
                    "engine", getattr(self.transcriber, "__name__", type(self.transcriber).__name__)
                ),
                **provenance,
            }, timing_uncertainty
        except (EOFError, OSError, RuntimeError, ValueError) as exc:
            return "", (), {
                "status": "failed", "deadline_s": self.asr_timeout_s,
                "error": type(exc).__name__,
            }, "asr_unavailable"
        finally:
            sender.close()
            receiver.close()
            if started:
                supervisor.join(0)
                if supervisor.is_alive():
                    _stop_supervisor(supervisor, supervisor.pid, worker_group)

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
            speech_regions = ()
            asr = {"status": "skipped_low_information", "deadline_s": self.asr_timeout_s}
            asr_degradation = None
            timing_uncertainty = None
        else:
            transcript, speech_regions, asr, timing_uncertainty = self._transcribe(
                decoded.audio_path, signal.size / rate,
            )
            asr_degradation = asr.get("status") == "timeout" and "asr_timeout" or (
                "asr_unavailable" if asr.get("status") == "failed" else None
            )
        if asr_degradation:
            degraded.append(asr_degradation)
        uncertainty_items = []
        if low_information:
            uncertainty_items.append("low_information")
        elif not transcript:
            uncertainty_items.append("speech_unconfirmed")
        if timing_uncertainty:
            uncertainty_items.append(timing_uncertainty)
        uncertainty = tuple(uncertainty_items)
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
