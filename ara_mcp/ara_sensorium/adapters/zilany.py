"""Guarded adapter for the Zilany 2014 auditory-nerve model."""

from __future__ import annotations

import hashlib
import importlib.util
import math
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

import numpy as np


@dataclass(frozen=True)
class NerveObservation:
    summary: Mapping[str, object]
    provenance: Mapping[str, object]
    artifacts: tuple[Path, ...]
    degradation: str | None = None


class ZilanyAdapter:
    """Expose Zilany only when both the compiled model and calibration exist.

    The reference implementation expects pressure in pascals.  Ordinary
    uploaded microphone samples have no pressure calibration, so the safe
    default is an explicit named degradation rather than a fabricated SPL.
    """

    def __init__(self, *, available: bool, source_digest: str = "", pa_per_unit: float | None = None):
        self.available = available
        self.source_digest = source_digest
        self.pa_per_unit = pa_per_unit

    @classmethod
    def discover(cls) -> "ZilanyAdapter":
        try:
            spec = importlib.util.find_spec("cochlea3.zilany2014")
        except ModuleNotFoundError:
            spec = None
        source = Path.home() / "sensorium-reference-sources/Cochlea3/cochlea3/zilany2014/zilany2014_rate.py"
        digest = hashlib.sha256(source.read_bytes()).hexdigest() if source.is_file() else ""
        configured = os.environ.get("ARA_MIC_PA_PER_UNIT", "").strip()
        try:
            calibration = float(configured) if configured else None
        except ValueError:
            calibration = None
        if calibration is not None and (not math.isfinite(calibration) or calibration <= 0):
            calibration = None
        return cls(available=bool(spec), source_digest=digest, pa_per_unit=calibration)

    def observe(self, waveform: np.ndarray, sample_rate: int, workdir: Path) -> NerveObservation:
        provenance = {
            "engine": "zilany2014_auditory_nerve",
            "available": self.available,
            "source_sha256": self.source_digest,
            "calibration": "relative_uncalibrated" if self.pa_per_unit is None else "pressure_calibrated",
        }
        # Never feed normalized microphone units into a model whose input is
        # physical pressure.  This avoids laundering an arbitrary scale into
        # an absolute loudness claim.
        if not self.available or self.pa_per_unit is None:
            return NerveObservation({}, provenance, (), "auditory_nerve_unavailable")
        try:
            from cochlea3 import run_zilany2014_rate
            from scipy.signal import resample_poly

            signal = np.asarray(waveform, dtype=np.float64)
            model_rate = 100_000
            if sample_rate != model_rate:
                divisor = math.gcd(sample_rate, model_rate)
                signal = resample_poly(signal, model_rate // divisor, sample_rate // divisor)
            signal *= self.pa_per_unit
            rates = run_zilany2014_rate(
                signal, model_rate, anf_types=["msr"], cf=(125, 7500, 12),
                powerlaw="approximate", species="human",
            )
            raw_rates = np.asarray([item["rate"] for item in rates], dtype=np.float32)
            values = np.mean(raw_rates, axis=1)
            if not values.size or not np.isfinite(values).all():
                raise ValueError("NERVE_NONFINITE")
            root = Path(workdir).absolute()
            for path in (root, *root.parents):
                if path.exists() and path.is_symlink():
                    raise ValueError("MEDIA_WORKDIR_UNSAFE")
            root.mkdir(parents=True, exist_ok=True, mode=0o700)
            temporary = root / ".zilany-rates.tmp.npz"
            target = root / "zilany-rates.npz"
            temporary.unlink(missing_ok=True)
            np.savez_compressed(temporary, relative_rates=raw_rates)
            os.replace(temporary, target)
            os.chmod(target, 0o600)
            summary = {
                "channels": int(values.size),
                "relative_rate_median": round(float(np.median(values)), 6),
                "relative_rate_p95": round(float(np.percentile(values, 95)), 6),
            }
            return NerveObservation(summary, provenance, (target,))
        except ValueError as exc:
            if str(exc) == "MEDIA_WORKDIR_UNSAFE":
                raise
            return NerveObservation(
                {}, {**provenance, "error": type(exc).__name__}, (), "auditory_nerve_unavailable"
            )
        except Exception as exc:
            return NerveObservation(
                {}, {**provenance, "error": type(exc).__name__}, (), "auditory_nerve_unavailable"
            )
