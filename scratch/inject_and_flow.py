import os, json, urllib.request
os.environ["WORKBENCH_DB"] = "/workspace/scratch/runtime/wb.sqlite3"
import sys
sys.path.insert(0, "/workspace/backend")
from app.store import store

BASE = "http://127.0.0.1:8011"

def call(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req) as r:
        return json.loads(r.read())

# 注入历史 nan 已确认配置 + 两笔误转复核（Q7 待接手、Q8 待接手）
with store.edit("threshold"):
    rows = store.rows("threshold")
    nid = max(int(r["id"]) for r in rows) + 1
    rows.append({"id": nid, "参数名称": "min_confidence", "当前阈值": "nan",
                 "生效时间": "2026-12-01 09:00", "调整原因": "误录", "登记编号": f"THRE-{nid:04d}",
                 "负责人": "管理员甲", "生效版本": "v1", "备注说明": "",
                 "status": "已确认", "pending": False, "abnormal": False})

def add_review(score):
    with store.edit("human_review"):
        rows = store.rows("human_review")
        rid = max(int(r["id"]) for r in rows) + 1
        rows.append({"id": rid, "原预测分类": "播放体验(低置信度)", "人工判定": "",
                     "修正原因": "低置信度自动转复核", "复核人": "", "登记编号": f"HUMA-{rid:04d}",
                     "负责人": "客服", "生效版本": "v1.0", "备注说明": f"满分{score}误转",
                     "status": "草稿", "pending": True, "abnormal": False,
                     "关联咨询编号": f"INQ-{rid}", "来源": "低置信度自动转复核",
                     "判停快照": {"best_score": score, "certain": False},
                     "接手状态": "待接手", "误转纠正状态": ""})
        return rid
q7, q8 = add_review(1.0), add_review(0.9)
print("注入 nan 配置与复核 Q7/Q8 =", q7, q8)

print("诊断异常数:", call("GET", "/api/threshold/diagnostics")["abnormal_count"])
print("feature 接口仍 200:", call("GET", "/api/feature/thresholds"))

# 坐席对 Q7 提交接手申请
claim = call("POST", f"/api/recovery/reviews/{q7}/claims", {"agent": "坐席小王"})["claim"]
print("Q7 申请:", claim["申请编号"], claim["state"])

# 恢复单受理 Q7、Q8
order = call("POST", "/api/recovery/orders", {"operator": "管理员乙", "review_ids": [q7, q8]})["order"]
print("恢复单子项:", [(i["review_id"], i["state"]) for i in order["items"]])

# 人工同时段发布有效门槛 0.22
e = call("POST", "/api/threshold", {"values": {"参数名称": "min_confidence", "当前阈值": "0.22", "生效时间": "t"}})
call("POST", f"/api/threshold/{e['entry']['id']}/actions", {"action": "更新阈值"})

# 执行 + 重试
res1 = call("POST", f"/api/recovery/orders/{order['id']}/execute")["order"]
res2 = call("POST", f"/api/recovery/orders/{order['id']}/execute")["order"]
print("执行次数:", res2["execution_count"], "| 阈值处置:", {a["参数名称"]: a["处置"] for a in res1["threshold_actions"]})
print("当前有效 min_confidence:", call("GET", "/api/feature/thresholds"))

# 坐席核对 Q7
print("Q7 核对:", call("GET", f"/api/recovery/claims/{claim['id']}")["state"])
# Q8 已纠正后再申请
c2 = call("POST", f"/api/recovery/reviews/{q8}/claims", {"agent": "坐席小李"})["claim"]
print("Q8 迟到申请:", c2["state"], "| 核对:", call("GET", f"/api/recovery/claims/{c2['id']}")["state"])
# 自查
scan = call("GET", "/api/recovery/reviews")["items"]
for it in scan:
    if it["review_id"] in (q7, q8):
        print("自查:", it["review_id"], it["来源"], it["接手状态"], it["误转纠正状态"] or "（在办）")
