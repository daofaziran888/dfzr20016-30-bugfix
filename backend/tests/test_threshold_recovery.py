"""异常阈值写入拦截、诊断与异常阈值恢复单的回归测试。

覆盖：
- min_confidence / confidence_margin 只接受 0~1 有限数字，拒绝 nan/inf/越界；
- 存量异常配置不再打挂查询接口，诊断可回查更新人并解释满分误判；
- 恢复单重试只记一次、不覆盖人工新发布的有效门槛；
- 只纠正无人接手的误转复核，在办复核保留原关联，无判停证据只列待核；
- 坐席接手申请先拿编号，再核对可接手或误转已纠正；
- 修复后新预测不残留 nan。
"""
from __future__ import annotations

import math
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest


@pytest.fixture(autouse=True)
def isolated_store():
    with tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False) as tf:
        db_path = tf.name
    os.environ["WORKBENCH_DB"] = db_path
    for mod in [k for k in list(sys.modules) if k.startswith("app")]:
        del sys.modules[mod]
    yield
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


def _seed_confirmed_threshold(param: str, value: str, operator: str = "t"):
    return _seed_row(
        "threshold", 参数名称=param, 当前阈值=value, 生效时间="2026-12-01",
        调整原因="test", 登记编号=f"THRE-{param}", 负责人=operator,
        生效版本="v1", 备注说明="", status="已确认",
    )


def _seed_misrouted_review(with_snapshot: bool = True):
    snapshot = (
        {"min_confidence": 0.15, "confidence_margin": 0.05,
         "best_score": 1.0, "runner_up_score": 0.0, "certain": False}
        if with_snapshot else None
    )
    return _seed_row(
        "human_review", 原预测分类="播放体验(低置信度)", 人工判定="",
        修正原因="低置信度自动转复核", 复核人="", 来源="低置信度自动转复核",
        登记编号="HUMA-MR", 负责人="客服", 生效版本="v1", 备注说明="误转",
        status="草稿", pending=True, abnormal=False,
        关联咨询编号="INQ-MR", 判停快照=snapshot,
        接手状态="待接手", 误转纠正状态="",
    )


class TestThresholdValidation:

    @pytest.mark.parametrize("value", ["nan", "NaN", "inf", "-inf", "Infinity", "1.2", "-0.1", "abc"])
    def test_reject_abnormal_min_confidence(self, value):
        from app.services.threshold import ThresholdService
        entry, missing = ThresholdService().create_entry({
            "参数名称": "min_confidence", "当前阈值": value, "生效时间": "2026-12-04",
        })
        assert entry is None and missing

    @pytest.mark.parametrize("value", ["nan", "inf", "2"])
    def test_reject_abnormal_margin(self, value):
        from app.services.threshold import ThresholdService
        entry, _ = ThresholdService().create_entry({
            "参数名称": "confidence_margin", "当前阈值": value, "生效时间": "2026-12-04",
        })
        assert entry is None

    @pytest.mark.parametrize("value", ["0", "0.0", "0.5", "1", "1.0"])
    def test_accept_boundary_finite_values(self, value):
        from app.services.threshold import ThresholdService
        entry, missing = ThresholdService().create_entry({
            "参数名称": "min_confidence", "当前阈值": value, "生效时间": "2026-12-04",
        })
        assert entry is not None and not missing

    def test_rejected_write_keeps_existing_valid_config(self):
        from app.services.threshold import ThresholdService
        svc = ThresholdService()
        entry, _ = svc.create_entry({
            "参数名称": "min_confidence", "当前阈值": "0.3", "生效时间": "2026-12-04",
        })
        svc.run_action(entry["id"], "更新阈值")
        bad, _ = svc.create_entry({
            "参数名称": "min_confidence", "当前阈值": "nan", "生效时间": "2026-12-04",
        })
        assert bad is None
        assert svc.get_effective_threshold("min_confidence") == 0.3

    def test_action_blocks_abnormal_value_even_if_row_exists(self):
        from app.services.threshold import ThresholdService
        from app.store import store
        # 绕过登记入口直接塞入 nan 草稿，动作生效前必须再拦一道。
        row = _seed_row(
            "threshold", 参数名称="min_confidence", 当前阈值="nan",
            生效时间="2026-12-04", 调整原因="x", 登记编号="THRE-X",
            负责人="t", 生效版本="v1", 备注说明="", status="草稿", pending=True,
        )
        entry, message = ThresholdService().run_action(row["id"], "更新阈值")
        assert entry is None and "有限数字" in message
        assert store.find("threshold", row["id"])["status"] == "草稿"


class TestAbnormalResidueDiagnosis:

    def test_feature_thresholds_never_emits_nan(self):
        from app.services.threshold_recovery import ThresholdRecoveryService  # noqa: F401
        from app.services.threshold import ThresholdService
        _seed_confirmed_threshold("min_confidence", "nan", operator="管理员甲")
        data = ThresholdService().get_all_thresholds()
        assert all(math.isfinite(v) for v in data.values())

    def test_diagnostics_lists_abnormal_record_and_operator(self):
        from app.services.threshold import ThresholdService
        _seed_confirmed_threshold("min_confidence", "nan", operator="管理员甲")
        diag = ThresholdService().diagnose()
        assert diag["abnormal_count"] == 1
        record = diag["abnormal_records"][0]
        assert record["负责人"] == "管理员甲" and record["异常阈值"] == "nan"
        assert "1.0" in diag["full_score_explanation"]

    def test_resolve_falls_back_to_default_with_note(self):
        from app.services.threshold import ThresholdService
        _seed_confirmed_threshold("min_confidence", "nan")
        resolved = ThresholdService().resolve_threshold("min_confidence")
        assert resolved["fell_back_to_default"] is True
        assert resolved["value"] == 0.15
        assert "默认值" in resolved["note"]

    def test_resolve_prefers_last_valid_confirmation(self):
        from app.services.threshold import ThresholdService
        good = _seed_confirmed_threshold("min_confidence", "0.18", operator="管理员乙")
        _seed_confirmed_threshold("min_confidence", "nan", operator="管理员甲")
        svc = ThresholdService()
        # nan 行后写入，但合法行仍可被解析到（异常行不参与有效值选择）。
        assert svc.get_effective_threshold("min_confidence") == 0.18
        assert good is not None


class TestRecoveryOrder:

    def _open_and_execute(self, review_id):
        from app.services.threshold_recovery import ThresholdRecoveryService
        svc = ThresholdRecoveryService()
        order, _ = svc.open_order(operator="管理员乙", review_ids=[review_id])
        return svc, svc.execute_order(order["id"])

    def test_execute_corrects_unclaimed_misroute(self):
        from app.store import store
        review = _seed_misrouted_review()
        _seed_confirmed_threshold("min_confidence", "nan")
        svc, (order, message) = self._open_and_execute(review["id"])
        assert order["status"] == "已执行"
        target = store.find("human_review", review["id"])
        assert target["status"] == "已撤回" and target["误转纠正状态"]
        # 异常行被撤回但原值保留备查。
        abnormal = [r for r in store.rows("threshold") if str(r.get("当前阈值")) == "nan"][0]
        assert abnormal["status"] == "已撤回"

    def test_retry_is_idempotent_single_execution(self):
        review = _seed_misrouted_review()
        _seed_confirmed_threshold("min_confidence", "nan")
        svc, (order, _) = self._open_and_execute(review["id"])
        again, message = svc.execute_order(order["id"])
        assert again["execution_count"] == 1
        assert "不重复" in message

    def test_manual_valid_threshold_not_overwritten(self):
        from app.services.threshold import ThresholdService
        review = _seed_misrouted_review()
        _seed_confirmed_threshold("min_confidence", "nan")
        svc, _ = self._open_and_execute(review["id"])
        # 恢复执行前/后人工发布的有效门槛必须保留。
        ts = ThresholdService()
        entry, _ = ts.create_entry({
            "参数名称": "min_confidence", "当前阈值": "0.22", "生效时间": "2026-12-04",
        })
        ts.run_action(entry["id"], "更新阈值")
        order2, _ = svc.open_order(operator="管理员丙", review_ids=[])
        svc.execute_order(order2["id"])
        assert ts.get_effective_threshold("min_confidence") == 0.22

    def test_claimed_review_keeps_original_link(self):
        from app.store import store
        review = _seed_misrouted_review()
        _seed_confirmed_threshold("min_confidence", "nan")
        from app.services.threshold_recovery import ThresholdRecoveryService
        svc = ThresholdRecoveryService()
        claim, _ = svc.request_claim(review["id"], "坐席小王")
        assert claim["申请编号"].startswith("CLAI-")
        order, _ = svc.open_order(operator="管理员乙", review_ids=[review["id"]])
        assert order["items"][0]["state"] == "在办复核"
        svc.execute_order(order["id"])
        target = store.find("human_review", review["id"])
        assert target["status"] == "草稿" and not target.get("误转纠正状态")

    def test_claim_resolve_approves_then_correction_supersedes(self):
        review = _seed_misrouted_review()
        from app.services.threshold_recovery import ThresholdRecoveryService
        svc = ThresholdRecoveryService()
        claim, _ = svc.request_claim(review["id"], "坐席小王")
        resolved = svc.resolve_claim(claim["id"])
        assert resolved["state"] == "可接手"

        other = _seed_misrouted_review()
        order, _ = svc.open_order(operator="管理员乙", review_ids=[other["id"]])
        svc.execute_order(order["id"])
        late_claim, _ = svc.request_claim(other["id"], "坐席小李")
        assert late_claim["state"] == "误转已纠正"
        assert svc.resolve_claim(late_claim["id"])["state"] == "误转已纠正"

    def test_unverifiable_review_only_listed(self):
        from app.services.threshold_recovery import ThresholdRecoveryService
        from app.store import store
        review = _seed_misrouted_review(with_snapshot=False)
        svc = ThresholdRecoveryService()
        order, _ = svc.open_order(operator="管理员乙", review_ids=[review["id"]])
        assert order["items"][0]["state"] == "待核"
        svc.execute_order(order["id"])
        assert store.find("human_review", review["id"])["status"] == "草稿"

    def test_scan_reviews_explains_sources(self):
        review = _seed_misrouted_review()
        from app.services.threshold_recovery import ThresholdRecoveryService
        scan = ThresholdRecoveryService().scan_misrouted_reviews()
        row = next(item for item in scan if item["review_id"] == review["id"])
        assert row["来源"] == "低置信度自动转复核"
        assert row["原判停可核实"] is True


class TestPredictionAfterFix:

    def test_new_prediction_has_no_nan(self):
        from app.services.intent_predict import IntentPredictService
        _seed_row("category", 类别名称="播放体验", 关键词集="播放,视频,卡顿",
                  优先级="1", 启用状态="已启用", status="已确认",
                  登记编号="C1", 负责人="t", 生效版本="v1", 备注说明="")
        _seed_row("keyword_lib", 关键词="视频播放卡顿", 所属类别="播放体验",
                  匹配权重="1.0", status="已确认", 登记编号="K1", 添加日期="2026-12-01",
                  负责人="t", 生效版本="v1", 备注说明="")
        _seed_confirmed_threshold("min_confidence", "nan")
        result = IntentPredictService().predict_intent("视频播放卡顿缓冲")
        assert math.isfinite(result["置信度分数"])
        assert math.isfinite(result["判停快照"]["min_confidence"])
        assert math.isfinite(result["判停快照"]["confidence_margin"])
