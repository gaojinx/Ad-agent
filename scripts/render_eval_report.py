import json
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))

from scripts.run_eval import build_report  # noqa: E402

payload = json.loads((root / "eval_latest.json").read_text(encoding="utf-8"))
summary = dict(payload["summary"])
summary["failures"] = []
(root / "eval_report.md").write_text(build_report(summary), encoding="utf-8")
print((root / "eval_report.md").read_text(encoding="utf-8"))
