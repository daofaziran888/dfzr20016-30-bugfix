import os, tempfile
os.environ["WORKBENCH_DB"] = tempfile.mktemp(suffix=".sqlite3")
import sys, math, json
sys.path.insert(0, "/workspace/backend")
from app.services.threshold import ThresholdService
from app.services.intent_predict import _get_threshold
from app.store import store

svc = ThresholdService()
e, _ = svc.create_entry({"参数名称": "min_confidence", "当前阈值": "nan", "生效时间": "2026-12-04 10:00"})
svc.run_action(e["id"], "更新阈值")
print("effective min_confidence:", svc.get_effective_threshold("min_confidence"))
print("json.dumps of thresholds:", json.dumps(svc.get_all_thresholds(), allow_nan=False))
