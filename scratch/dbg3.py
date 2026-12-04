import os, tempfile
os.environ["WORKBENCH_DB"] = tempfile.mktemp(suffix=".sqlite3")
import sys
sys.path.insert(0, "/workspace/backend")
from app.store import store
from tests.test_threshold_recovery import _seed_confirmed_threshold, _seed_misrouted_review
from app.services.threshold_recovery import ThresholdRecoveryService
review = _seed_misrouted_review()
_seed_confirmed_threshold("min_confidence", "nan")
svc = ThresholdRecoveryService()
order, msg1 = svc.open_order(operator="乙", review_ids=[review["id"]])
print("open:", msg1, order["abnormal_configs"])
order2, msg2 = svc.execute_order(order["id"])
print("exec:", msg2)
print("actions:", order2["threshold_actions"])
for r in store.rows("threshold"):
    if r.get("参数名称") == "min_confidence":
        print(r["id"], r.get("当前阈值"), r["status"])
