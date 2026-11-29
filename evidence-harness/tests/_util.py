import json
from pathlib import Path
FX = Path(__file__).resolve().parent.parent / "fixtures"
def load(rel):
    return json.loads((FX / rel).read_text())
