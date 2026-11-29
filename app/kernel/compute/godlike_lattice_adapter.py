from pathlib import Path
from typing import Any, Mapping
from app.kernel.compute.crystal_lattice_spine import default_lattice

LATTICE_ROOT = Path("/data/edgebox/godlike-lattice")

class _NullRegistry:
    def get(self, cid): return None
    def record_negative(self, *a, **k): pass

def lookup_godlike(text: str, env: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
    t = (text or "").lower()
    if any(k in t for k in ("ttl", "lru", "cache", "get_cached_value", "move_to_end")):
        family = "ttl_lru_cache_repair"
    elif any(k in t for k in ("money", "csv", "decimal", "parse_money")):
        family = "money_csv_parser_repair"
    elif any(k in t for k in ("retry", "retry-after", "retry_after")):
        family = "retry_after_parser_repair"
    else:
        family = text
    try:
        lattice = default_lattice(LATTICE_ROOT, _NullRegistry())
        crystal_id = lattice.best_for_family(family)
        if not crystal_id:
            return None
        return {
            "crystal_id": crystal_id,
            "task_family": family,
            "storage_path": str(LATTICE_ROOT),
            "source": "godlike_lattice",
            "status": "promoted",
        }
    except Exception:
        return None
