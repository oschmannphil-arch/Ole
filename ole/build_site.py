"""Baut das statische Dashboard: site/index.html + site/data.json."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

from .analyze import CRITERIA
from .main import load_config
from .store import now_iso

ROOT = Path(__file__).resolve().parent.parent


def build(data_dir: Path = ROOT / "data", out_dir: Path = ROOT / "site") -> Path:
    cfg = load_config()
    out_dir.mkdir(parents=True, exist_ok=True)

    def load(name, default):
        path = data_dir / name
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default

    data = {
        "erstellt": now_iso(),
        "status": load("status.json", {}),
        "bewertungen": load("assessments.json", []),
        "analysen": load("analyses.json", {}),
        "kriterien": CRITERIA,
        "gewichte": cfg["weights"],
        "top": cfg["top"],
        "sektoren": cfg["sectors"],
    }
    (out_dir / "data.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    shutil.copy(ROOT / "web" / "index.html", out_dir / "index.html")
    (out_dir / ".nojekyll").write_text("")
    return out_dir


if __name__ == "__main__":
    data_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "data"
    print(f"Dashboard gebaut: {build(data_dir)}")
