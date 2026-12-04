import os, tempfile
os.environ["WORKBENCH_DB"] = tempfile.mktemp(suffix=".sqlite3")
import sys
sys.path.insert(0, "/workspace/backend")
from app.services.threshold import ThresholdService
from app.store import store

svc = ThresholdService()
for bad in ("nan", "inf", "-inf", "NaN", "1.5", "-0.2", "0.3"):
    e, missing = svc.create_entry({"参数名称": "min_confidence", "当前阈值": bad, "生效时间": "2026-12-04 10:00"})
    print(repr(bad), "->", "created" if e else f"rejected: {missing}")
    if e:
        entry, msg = svc.run_action(e["id"], "更新阈值")
        print("   action:", msg)

from fastapi.testclient import TestClient
from app.main import app
client = TestClient(app)
r = client.get("/api/feature/thresholds")
print("status:", r.status_code)
print("body head:", r.text[:200])
r2 = client.get("/api/threshold")
print("list status:", r2.status_code, r2.text[:120])
