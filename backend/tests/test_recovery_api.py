"""阈值诊断与恢复单的 HTTP 接口回归测试。"""
from __future__ import annotations

import math
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi.testclient import TestClient


@pytest.fixture(autouse=True)
def isolated_client():
    with tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False) as tf:
        db_path = tf.name
    os.environ["WORKBENCH_DB"] = db_path
    for mod in [k for k in list(sys.modules) if k.startswith("app")]:
        del sys.modules[mod]
    from app.main import app
    yield TestClient(app)
    try:
        os.unlink(db_path)
    except OSError:
        pass


def _seed_row(module: str, **fields):
    from app.store import store
    with store.edit(module):
        rows = store.rows(module)
        nid = max((int(r.get("id", 0)) for r in rows), default=0) + 1
        entry = {"id": nid, "pending": False, "abnormal": False}
        entry.update(fields)
        rows.append(entry)
    return entry


def test_threshold_create_rejects_nan_over_http(isolated_client):
    client = isolated_client
    resp = client.post("/api/threshold", json={"values": {
        "参数名称": "min_confidence", "当前阈值": "nan", "生效时间": "2026-12-04",
    }})
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is False and "有限数字" in body["message"]


def test_feature_thresholds_still_works_with_abnormal_residue(isolated_client):
    client = isolated_client
    _seed_row("threshold", 参数名称="min_confidence", 当前阈值="nan",
              生效时间="2026-12-01", 调整原因="误录", 登记编号="THRE-9",
              负责人="管理员甲", 生效版本="v1", 备注说明="", status="已确认")
    # 修复前这里会因 NaN 触发 500。
    resp = client.get("/api/feature/thresholds")
    assert resp.status_code == 200
    assert all(math.isfinite(v) for v in resp.json().values())

    diag = client.get("/api/threshold/diagnostics")
    assert diag.status_code == 200
    payload = diag.json()
    assert payload["abnormal_records"][0]["负责人"] == "管理员甲"


def test_recovery_order_flow_over_http(isolated_client):
    client = isolated_client
    _seed_row("threshold", 参数名称="min_confidence", 当前阈值="nan",
              生效时间="2026-12-01", 调整原因="误录", 登记编号="THRE-9",
              负责人="管理员甲", 生效版本="v1", 备注说明="", status="已确认")
    review = _seed_row(
        "human_review", 原预测分类="播放体验(低置信度)", 人工判定="",
        修正原因="低置信度自动转复核", 来源="低置信度自动转复核",
        复核人="", 登记编号="HUMA-9", 负责人="客服", 生效版本="v1", 备注说明="",
        status="草稿", pending=True, abnormal=False,
        判停快照={"min_confidence": 0.15, "certain": False},
        接手状态="待接手", 误转纠正状态="",
    )

    opened = client.post("/api/recovery/orders", json={
        "operator": "管理员乙", "review_ids": [review["id"]],
    })
    assert opened.status_code == 200
    order_id = opened.json()["order"]["id"]

    executed = client.post(f"/api/recovery/orders/{order_id}/execute")
    assert executed.status_code == 200
    assert executed.json()["order"]["execution_count"] == 1

    retried = client.post(f"/api/recovery/orders/{order_id}/execute")
    assert retried.json()["order"]["execution_count"] == 1

    scan = client.get("/api/recovery/reviews")
    assert scan.status_code == 200
    row = next(item for item in scan.json()["items"] if item["review_id"] == review["id"])
    assert row["误转纠正状态"] or row["接手状态"] == "误转已纠正"


def test_claim_then_resolve_over_http(isolated_client):
    client = isolated_client
    review = _seed_row(
        "human_review", 原预测分类="播放体验(低置信度)", 人工判定="",
        修正原因="低置信度自动转复核", 来源="低置信度自动转复核",
        复核人="", 登记编号="HUMA-10", 负责人="客服", 生效版本="v1", 备注说明="",
        status="草稿", pending=True, abnormal=False,
        判停快照={"min_confidence": 0.15, "certain": False},
        接手状态="待接手", 误转纠正状态="",
    )
    claim_resp = client.post(f"/api/recovery/reviews/{review['id']}/claims", json={"agent": "坐席小王"})
    assert claim_resp.status_code == 200
    claim = claim_resp.json()["claim"]
    resolved = client.get(f"/api/recovery/claims/{claim['id']}")
    assert resolved.json()["state"] == "可接手"
