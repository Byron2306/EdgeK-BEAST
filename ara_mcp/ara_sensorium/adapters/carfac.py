"""Bounded adapter for Google's NumPy CARFAC reference implementation."""

from __future__ import annotations

import hashlib
import importlib.util
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Mapping

import numpy as np


@dataclass(frozen=True)
class CarfacObservation:
    summary: Mapping[str, object]
    provenance: Mapping[str, object]
    artifacts: tuple[Path, ...]
    degradation: str | None = None


class CarfacAdapter:
    """Run real CARFAC when its local reference source is available.

    The model is processed in one-second chunks and reduced to 10 ms/channel
    arrays before persistence.  No raw model array or absolute path crosses
    the adapter boundary in ``summary`` or ``provenance``.
    """

    def __init__(self, source: Path | None):
        self.source = source
        self.available = bool(source and source.is_file())
        self._module: ModuleType | None = None

    @classmethod
    def discover(cls) -> "CarfacAdapter":
        configured = os.environ.get("ARA_CARFAC_SOURCE", "").strip()
        candidates = []
        if configured:
            candidate = Path(configured).expanduser()
            candidates.append(candidate / "carfac.py" if candidate.is_dir() else candidate)
        try:
            spec = importlib.util.find_spec("carfac.np.carfac")
        except ModuleNotFoundError:
            spec = None
        if spec and spec.origin:
            candidates.append(Path(spec.origin))
        candidates.append(
            Path.home() / "sensorium-reference-sources/CARFAC/python/src/carfac/np/carfac.py"
        )
        return cls(next((path.resolve() for path in candidates if path.is_file()), None))

    def _load(self) -> ModuleType:
        if not self.available or self.source is None:
            raise RuntimeError("carfac source unavailable")
        if self._module is None:
            name = "_ara_google_carfac_numpy"
            spec = importlib.util.spec_from_file_location(name, self.source)
            if spec is None or spec.loader is None:
                raise RuntimeError("carfac source unavailable")
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            try:
                spec.loader.exec_module(module)
            except Exception:
                sys.modules.pop(name, None)
                raise
            self._module = module
        return self._module

    @staticmethod
    def _safe_workdir(workdir: Path) -> Path:
        root = Path(workdir).absolute()
        for path in (root, *root.parents):
            if path.exists() and path.is_symlink():
                raise ValueError("MEDIA_WORKDIR_UNSAFE")
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        if root.is_symlink() or not root.is_dir():
            raise ValueError("MEDIA_WORKDIR_UNSAFE")
        return root

    def observe(self, waveform: np.ndarray, sample_rate: int, workdir: Path) -> CarfacObservation:
        source_digest = hashlib.sha256(self.source.read_bytes()).hexdigest() if self.source else ""
        provenance = {
            "engine": "google_carfac_numpy",
            "available": self.available,
            "source_sha256": source_digest,
        }
        if not self.available:
            return CarfacObservation({}, provenance, (), "carfac_unavailable")
        try:
            model = self._load()
            signal = np.asarray(waveform, dtype=np.float32).reshape(-1)
            if signal.size == 0 or sample_rate <= 0:
                raise ValueError("INVALID_AUDIO")
            cfp = model.carfac_init(model.design_carfac(fs=sample_rate, n_ears=1))
            hop = max(1, int(round(sample_rate * 0.010)))
            chunk_size = max(hop, sample_rate)
            nap_frames: list[np.ndarray] = []
            bm_frames: list[np.ndarray] = []
            ohc_frames: list[np.ndarray] = []
            agc_frames: list[np.ndarray] = []
            for start in range(0, signal.size, chunk_size):
                naps, cfp, bm, ohc, agc = model.run_segment(cfp, signal[start:start + chunk_size])
                arrays = [np.asarray(item[:, :, 0], dtype=np.float32) for item in (naps, bm, ohc, agc)]
                usable = arrays[0].shape[0] // hop * hop
                if not usable:
                    continue
                nap, basilar, outer, gain = [item[:usable].reshape(-1, hop, item.shape[1]) for item in arrays]
                nap_frames.append(np.mean(nap, axis=1))
                bm_frames.append(np.sqrt(np.mean(np.square(basilar), axis=1)))
                ohc_frames.append(np.mean(np.abs(outer), axis=1))
                agc_frames.append(np.mean(np.abs(gain), axis=1))
            if not nap_frames:
                raise ValueError("CARFAC_NO_FRAMES")
            stored = {
                "nap_mean": np.concatenate(nap_frames).astype(np.float32),
                "bm_rms": np.concatenate(bm_frames).astype(np.float32),
                "ohc_activity": np.concatenate(ohc_frames).astype(np.float32),
                "agc_activity": np.concatenate(agc_frames).astype(np.float32),
                "center_hz": np.asarray(cfp.pole_freqs, dtype=np.float32),
            }
            if not all(np.isfinite(array).all() for array in stored.values()):
                raise ValueError("CARFAC_NONFINITE")
            root = self._safe_workdir(workdir)
            temporary = root / ".carfac-10ms.tmp.npz"
            target = root / "carfac-10ms.npz"
            temporary.unlink(missing_ok=True)
            np.savez_compressed(temporary, **stored)
            os.replace(temporary, target)
            os.chmod(target, 0o600)
            nap_values = stored["nap_mean"]
            summary = {
                "frame_ms": 10,
                "frames": int(nap_values.shape[0]),
                "channels": int(nap_values.shape[1]),
                "nap_relative_median": round(float(np.median(nap_values)), 6),
                "nap_relative_p95": round(float(np.percentile(nap_values, 95)), 6),
                "bm_relative_rms": round(float(np.sqrt(np.mean(np.square(stored["bm_rms"])))), 6),
                "ohc_relative_p95": round(float(np.percentile(stored["ohc_activity"], 95)), 6),
                "agc_relative_p95": round(float(np.percentile(stored["agc_activity"], 95)), 6),
            }
            return CarfacObservation(summary, provenance, (target,))
        except ValueError as exc:
            if str(exc) == "MEDIA_WORKDIR_UNSAFE":
                raise
            return CarfacObservation(
                {}, {**provenance, "error": type(exc).__name__}, (), "carfac_unavailable"
            )
        except Exception as exc:
            return CarfacObservation(
                {}, {**provenance, "error": type(exc).__name__}, (), "carfac_unavailable"
            )
