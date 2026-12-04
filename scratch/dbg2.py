import os, tempfile
os.environ["WORKBENCH_DB"] = tempfile.mktemp(suffix=".sqlite3")
import sys
sys.path.insert(0, "/workspace/backend")
from app.store import store
from app.services.threshold_recovery import ThresholdRecoveryService
store.ensure_module("threshold_recovery"); store.ensure_module("review_claim")
with store.edit("human_review"):
    rows = store.rows("human_review")
    rid = max(int(r["id"]) for r in rows) + 1
    rows.append({"id": rid, "原预测分类": "x", "人工判定": "", "修正原因": "低置信度自动转复核",
                 "复核人": "", "登记编号": f"H{rid}", "负责人": "", "生效版本": "v1", "备注说明": "",
                 "status": "草稿", "pending": True, "abnormal": False,
                 "判停快照": {"a": 1}, "接手状态": "待接手", "误转纠正状态": "", "来源": "低置信度自动转复核"})
rec = ThresholdRecoveryService()
claim, msg = rec.request_claim(rid, "小王")
print(claim["state"], msg)
order, m = rec.open_order(operator="乙", review_ids=[rid])
print(order["items"])
