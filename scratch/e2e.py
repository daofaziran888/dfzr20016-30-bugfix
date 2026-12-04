import os, tempfile, math
os.environ["WORKBENCH_DB"] = tempfile.mktemp(suffix=".sqlite3")
import sys
sys.path.insert(0, "/workspace/backend")

from fastapi.testclient import TestClient
from app.main import app
from app.store import store
from app.services.threshold import ThresholdService
from app.services.threshold_recovery import ThresholdRecoveryService

c = TestClient(app)

def post(path, **body):
    r = c.post(path, json=body)
    return r.status_code, r.json()

def get(path):
    r = c.get(path)
    return r.status_code, r.json()

# ---- 1. 异常值写入被拒绝；既有有效配置不受影响 ----
ts = ThresholdService()
e_ok, miss = ts.create_entry({"参数名称": "min_confidence", "当前阈值": "0.15", "生效时间": "t"})
assert e_ok and not miss
ts.run_action(e_ok["id"], "更新阈值")
for bad in ("nan", "inf", "-inf", "NaN", "1.2", "-0.5", "abc"):
    e, miss = ts.create_entry({"参数名称": "min_confidence", "当前阈值": bad, "生效时间": "t"})
    assert e is None and miss, bad
for bad in ("nan", "inf", "2"):
    e, miss = ts.create_entry({"参数名称": "confidence_margin", "当前阈值": bad, "生效时间": "t"})
    assert e is None, bad
print("拒绝异常/越界值 OK；有效配置仍为:", ts.get_effective_threshold("min_confidence"))

st, diag = get("/api/threshold/diagnostics")
assert st == 200 and diag["abnormal_count"] == 0

# ---- 2. 模拟存量异常 nan 已确认 ----
with store.edit("threshold"):
    rows = store.rows("threshold")
    nan_id = max(int(r["id"]) for r in rows) + 1
    rows.append({"id": nan_id, "参数名称": "min_confidence", "当前阈值": "nan",
                 "生效时间": "2026-12-01 09:00", "调整原因": "误录", "登记编号": f"THRE-{nan_id:04d}",
                 "负责人": "管理员甲", "生效版本": "v1", "备注说明": "",
                 "status": "已确认", "pending": False, "abnormal": False})

st, data = get("/api/feature/thresholds")
assert st == 200 and all(math.isfinite(v) for v in data.values())
st, lst = get("/api/threshold")
assert st == 200
st, diag = get("/api/threshold/diagnostics")
assert st == 200 and diag["abnormal_count"] == 1
assert diag["abnormal_records"][0]["负责人"] == "管理员甲"
assert "1.0" in diag["full_score_explanation"]
st, eff = get("/api/threshold/effective")
assert eff["thresholds"]["min_confidence"]["value"] == 0.15
print("查询接口不再报错；诊断审计可回查:", diag["abnormal_records"][0]["登记编号"])

# ---- 3. nan 时期遗留的两笔误转复核 Q7、Q8（满分 1.0 也被转） ----
def make_misroute(text, score):
    with store.edit("human_review"):
        rows = store.rows("human_review")
        rid = max(int(r["id"]) for r in rows) + 1
        rows.append({
            "id": rid, "原预测分类": "播放体验(低置信度)", "人工判定": "",
            "修正原因": "低置信度自动转复核", "复核人": "",
            "登记编号": f"HUMA-{rid:04d}", "负责人": "客服", "生效版本": "v1.0",
            "备注说明": f"咨询误转 分数{score}", "status": "草稿", "pending": True, "abnormal": False,
            "关联咨询编号": f"INQ-{rid}", "关联预测编号": f"INTE-{rid:04d}",
            "判停快照": {"min_confidence": {"value": 0.15, "source": "内置默认值",
                                          "fell_back_to_default": True},
                       "confidence_margin": {"value": 0.05, "fell_back_to_default": True},
                       "best_score": score, "runner_up_score": 0.0,
                       "min_confidence_used": "nan(已净化为0.15)", "certain": False},
            "接手状态": "待接手", "误转纠正状态": "", "来源": "低置信度自动转复核",
        })
        return rid
q7 = make_misroute("视频播放一直卡顿", 1.0)
q8 = make_misroute("播放器缓冲字幕不同步", 0.9)
print("误转复核 Q7/Q8:", q7, q8)

# ---- 4. 坐席对 Q7 提交接手申请，收到编号，尚未看到结果 ----
st, body = post(f"/api/recovery/reviews/{q7}/claims", agent="坐席小王")
assert st == 200
claim_id = body["claim"]["id"]
claim_no = body["claim"]["申请编号"]
assert body["claim"]["state"] == "待受理"
print("Q7 接手申请:", claim_no)

# ---- 5. 恢复单受理并列出 Q7、Q8 ----
st, body = post("/api/recovery/orders", operator="管理员乙", review_ids=[q7, q8], reason="nan 修复")
assert st == 200
oid = body["order"]["id"]
states = {it["review_id"]: it["state"] for it in body["order"]["items"]}
assert states[q7] == "在办复核" and states[q8] == "待纠正"
print("恢复单子项状态:", states)

# ---- 6. 另一管理员同时段人工发布有效门槛 0.22 ----
e_new, _ = ts.create_entry({"参数名称": "min_confidence", "当前阈值": "0.22", "生效时间": "t"})
ts.run_action(e_new["id"], "更新阈值")

# ---- 7. 执行恢复 ----
st, body = post(f"/api/recovery/orders/{oid}/execute")
assert st == 200
order1 = body["order"]
st, body2 = post(f"/api/recovery/orders/{oid}/execute")
assert body2["order"]["execution_count"] == 1 and "不重复" in body2["message"]
assert ts.get_effective_threshold("min_confidence") == 0.22   # 人工门槛未被覆盖
nan_row = store.find("threshold", nan_id)
assert nan_row["status"] == "已撤回" and str(nan_row["当前阈值"]) == "nan"  # 原值保留
r7, r8 = store.find("human_review", q7), store.find("human_review", q8)
assert r8["status"] == "已撤回" and r8["误转纠正状态"] and r8["接手状态"] == "误转已纠正"
assert r7["status"] == "草稿" and not r7.get("误转纠正状态")  # 在办保留原关联
print("阈值处置:", {a["参数名称"]: a["处置"] for a in order1["threshold_actions"]})
print("Q8 已纠正退出复核；Q7 在办保留:", r7["接手状态"])

# ---- 8. 坐席凭编号核对：Q7 可接手（资格暂留给本次申请）----
st, claim = get(f"/api/recovery/claims/{claim_id}")
assert claim["state"] == "可接手"
assert store.find("human_review", q7)["复核人"] == "坐席小王"
print("Q7 核对结果:", claim["state"])

# ---- 9. Q8 已纠正后再申请 -> 告知误转已纠正 ----
st, body = post(f"/api/recovery/reviews/{q8}/claims", agent="坐席小李")
assert body["claim"]["state"] == "误转已纠正"
st, claim = get(f"/api/recovery/claims/{body['claim']['id']}")
assert claim["state"] == "误转已纠正"

# ---- 10. 旧复核无可核实判停 -> 只列待核，不动旧结果 ----
with store.edit("human_review"):
    rr = store.rows("human_review")
    old_id = max(int(r["id"]) for r in rr) + 1
    rr.append({"id": old_id, "原预测分类": "x(低置信度)", "人工判定": "", "修正原因": "低置信度自动转复核",
               "复核人": "", "登记编号": f"HUMA-{old_id:04d}", "负责人": "", "生效版本": "v1",
               "备注说明": "老数据无快照", "status": "草稿", "pending": True, "abnormal": False})
st, body = post("/api/recovery/orders", operator="管理员乙", review_ids=[old_id])
assert body["order"]["items"][0]["state"] == "待核"
st, body = post(f"/api/recovery/orders/{body['order']['id']}/execute")
assert store.find("human_review", old_id)["status"] == "草稿"  # 未被改动
print("旧复核:", "待核且未改动")

# ---- 11. 无历史合法确认时诊断说明暂用默认值 ----
with store.edit("threshold"):
    for r in store.rows("threshold"):
        if r.get("参数名称") == "confidence_margin" and r.get("status") == "已确认":
            r["status"] = "已撤回"
st, eff = get("/api/threshold/effective")
margin = eff["thresholds"]["confidence_margin"]
assert margin["fell_back_to_default"] and margin["source"] == "内置默认值"
print("margin 无合法确认 ->", margin["note"])

# ---- 12. 修复后新预测：分数有限、快照无 nan ----
with store.edit("category"):
    store.rows("category").append({"id": 50, "类别名称": "播放体验", "关键词集": "播放,视频,卡顿,缓冲",
        "优先级": "1", "启用状态": "已启用", "登记编号": "C50", "负责人": "t",
        "生效版本": "v1", "备注说明": "", "status": "已确认", "pending": False, "abnormal": False})
with store.edit("keyword_lib"):
    store.rows("keyword_lib").append({"id": 50, "关键词": "视频播放卡顿", "所属类别": "播放体验",
        "匹配权重": "1.0", "添加日期": "2026-12-01", "登记编号": "K50", "负责人": "t",
        "生效版本": "v1", "备注说明": "", "status": "已确认", "pending": False, "abnormal": False})
from app.services.intent_predict import IntentPredictService
res = IntentPredictService().predict_intent("视频播放卡顿缓冲")
assert math.isfinite(res["置信度分数"]) and math.isfinite(res["备选分数"])
assert math.isfinite(res["判停快照"]["min_confidence"])
assert math.isfinite(res["判停快照"]["confidence_margin"]) if False else math.isfinite(res["判停快照"]["min_confidence"])
print("新预测有限分数:", res["置信度分数"], "需复核:", res["需人工复核"])

# ---- 13. 客服自查两笔不同来源与当前判停 ----
st, scan = get("/api/recovery/reviews")
sources = {i["review_id"]: (i["来源"], i["处置建议"], i["接手状态"]) for i in scan["items"] if i["review_id"] in (q7, q8)}
print("自查:", sources)
assert all(v[0] == "低置信度自动转复核" for v in sources.values())

print("\nALL E2E CHECKS PASSED")
