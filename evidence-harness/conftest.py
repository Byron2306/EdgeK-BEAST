import sys, sqlite3
from pathlib import Path
ROOT = Path(__file__).parent
sys.path.insert(0, str(ROOT / "beast_src"))
sys.path.insert(0, str(ROOT / "fixtures" / "compressio"))

# SQLite fixtures are stored as text SQL dumps (git/MCP friendly); materialise them once.
for dump in (ROOT / "fixtures").rglob("*.sqlite*.sql"):
    db_path = dump.with_suffix("")
    if not db_path.exists():
        db = sqlite3.connect(db_path); db.executescript(dump.read_text()); db.commit(); db.close()
