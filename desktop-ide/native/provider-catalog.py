"""Refresh public model metadata used by the offline IDE. No inference or account keys."""
import json
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import urlopen

revision = "8a711f23e09f2e57197be5fb247bdba314a3db8e"
reference = f"https://raw.githubusercontent.com/BerriAI/litellm/{revision}/model_prices_and_context_window.json"
providers = {"NVIDIA NIM": ("nvidia_nim",), "Anthropic": ("anthropic",), "Google Gemini": ("gemini",),
             "Cohere": ("cohere", "cohere_chat"), "Novita": ("novita",), "Cerebras": ("cerebras",)}
official = {"NVIDIA NIM": "https://integrate.api.nvidia.com/v1/models",
            "Cerebras": "https://api.cerebras.ai/public/v1/models"}


def fetch(url):
    with urlopen(url, timeout=30) as response:
        return json.load(response)


def main():
    catalog = fetch(reference)
    groups = {}
    for label, names in providers.items():
        ids = set()
        for key, record in catalog.items():
            if record.get("litellm_provider") in names and record.get("mode") in {"chat", "completion", "responses"}:
                ids.add(key.split("/", 1)[1] if key.partition("/")[0] in names else key)
        vendor = sorted({item["id"] for item in fetch(official[label])["data"]}) if label in official else []
        groups[label] = {"reference": sorted(ids), "provider_listing": vendor, "provider_url": official.get(label)}
    payload = {"captured_at": datetime.now(timezone.utc).isoformat(), "reference_url": reference, "providers": groups}
    path = Path(__file__).resolve().parents[1] / "renderer/assets/hosted-models.json"
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
