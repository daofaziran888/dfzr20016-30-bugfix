"""异常阈值恢复单领域服务。

场景：历史上 nan/inf 等异常阈值被写入并生效，导致查询接口报错、满分咨询被误转人工。
本服务负责两件事：
1. 阈值恢复：把异常已确认配置撤回并恢复到最近一次合法确认（无合法确认时暂用默认值）；
   恢复重试幂等、只记一次；同一时段人工明确发布的有效门槛不能被迟到的恢复工作覆盖。
2. 误转纠正：只纠正尚未被坐席接手的误转复核；已经成立的在办复核继续保留原关联；
   旧复核没有可核实原判停记录时只列「待核」，不擅自回改旧模型结果。

坐席侧另提供接手申请：申请拿到编号但尚未看到结果时，恢复端保留本次申请的办理资格，
坐席可在人工复核侧再核对能否接手，或查到本次误转已被纠正。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.services.threshold import (
    DEFAULT_THRESHOLDS,
    PROBABILITY_PARAMS,
    ThresholdService,
    is_abnormal_value,
)
from app.store import store

RECOVERY_MODULE = "threshold_recovery"
CLAIM_MODULE = "review_claim"

# 恢复单子项状态
ITEM_PENDING = "待纠正"        # 无人接手、原判停可核实，等待恢复执行
ITEM_VERIFY_ONLY = "待核"      # 旧复核没有可核实的原判停记录，只列出不自动处理
ITEM_CLAIMED = "在办复核"      # 已被坐席接手/已有在办申请，保留原关联不动
ITEM_CORRECTED = "已纠正"      # 本次恢复已纠正误转
ITEM_SKIPPED = "已跳过"        # 重试时无需再处理（幂等）

CLAIM_PENDING = "待受理"
CLAIM_APPROVED = "可接手"
CLAIM_SUPERSEDED = "误转已纠正"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


class ThresholdRecoveryService:
    """异常阈值恢复单：受理、执行（幂等）、坐席接手申请与自查。"""

    def __init__(self) -> None:
        self.threshold_service = ThresholdService()
        store.ensure_module(RECOVERY_MODULE)
        store.ensure_module(CLAIM_MODULE)

    # ------------------------------------------------------------------
    # 误转复核扫描与判停可核实性
    # ------------------------------------------------------------------
    @staticmethod
    def _review_verifiable(review: dict[str, Any]) -> bool:
        """是否存在可核实的原判停记录。"""
        snapshot = review.get("判停快照")
        return isinstance(snapshot, dict) and bool(snapshot)

    @staticmethod
    def _review_open(review: dict[str, Any]) -> bool:
        """复核是否仍处于无人接手的开放状态（含已暂留申请资格的待受理笔）。"""
        if review.get("status") in ("已确认", "已撤回"):
            return False
        if review.get("人工判定"):
            return False
        # 「接手申请待受理」仍未真正办结，恢复端把办理资格留给这次申请，
        # 恢复单不得自动纠正它；坐席凭申请编号仍可完成接手。
        if review.get("接手状态") in ("已接手", "误转已纠正"):
            return False
        return True

    def scan_misrouted_reviews(self) -> list[dict[str, Any]]:
        """自查当前人工复核列表中每笔的来源与当前判停状态（只读）。"""
        result: list[dict[str, Any]] = []
        for review in store.rows("human_review"):
            verifiable = self._review_verifiable(review)
            open_state = self._review_open(review)
            result.append({
                "review_id": review.get("id"),
                "登记编号": review.get("登记编号"),
                "关联咨询编号": review.get("关联咨询编号", ""),
                "来源": review.get("来源") or (
                    "低置信度自动转复核" if "低置信度" in str(review.get("修正原因", "")) else "人工登记复核"
                ),
                "原判停可核实": verifiable,
                "当前状态": review.get("status"),
                "接手状态": review.get("接手状态", "待接手"),
                "误转纠正状态": review.get("误转纠正状态", ""),
                "判停快照": review.get("判停快照") if verifiable else None,
                "处置建议": (
                    "可由恢复单纠正" if open_state and verifiable
                    else "只列待核" if not verifiable
                    else "在办复核保留原关联"
                ),
            })
        return result

    def _build_review_item(self, review: dict[str, Any]) -> dict[str, Any]:
        if not self._review_verifiable(review):
            state = ITEM_VERIFY_ONLY
        elif review.get("接手状态") in ("接手申请待受理", "已接手"):
            # 已有坐席申请或接手：办理资格已暂留/在办，恢复单不自动纠正。
            state = ITEM_CLAIMED
        elif not self._review_open(review):
            state = ITEM_CLAIMED
        else:
            state = ITEM_PENDING
        return {
            "review_id": review.get("id"),
            "登记编号": review.get("登记编号"),
            "关联咨询编号": review.get("关联咨询编号", ""),
            "来源": review.get("来源") or "低置信度自动转复核",
            "state": state,
            "corrected": False,
            "note": ("在办复核继续保有原关联" if state == ITEM_CLAIMED else
                     "旧复核没有可核实的原判停记录，只列待核，不回改旧模型结果"
                     if state == ITEM_VERIFY_ONLY else ""),
        }

    # ------------------------------------------------------------------
    # 恢复单受理
    # ------------------------------------------------------------------
    def open_order(
        self,
        *,
        operator: str,
        review_ids: list[int] | None = None,
        reason: str = "",
    ) -> tuple[dict[str, Any] | None, str]:
        """受理一张异常阈值恢复单；可指定复核 id（如 Q7、Q8），缺省扫描全部误转。"""
        with store.edit(RECOVERY_MODULE):
            rows = store.rows(RECOVERY_MODULE)

            # 异常阈值盘点：只收集当前仍残留的已确认异常配置（合法参数名内）。
            valid_params = set(self.threshold_service.VALID_PARAMS)
            abnormal_configs: list[dict[str, Any]] = []
            for row in store.rows("threshold"):
                param = str(row.get("参数名称", ""))
                if (param in valid_params
                        and row.get("status") == "已确认"
                        and is_abnormal_value(param, row.get("当前阈值"))):
                    abnormal_configs.append({
                        "config_id": row.get("id"),
                        "登记编号": row.get("登记编号"),
                        "参数名称": param,
                        "异常阈值": str(row.get("当前阈值")),
                        "负责人": row.get("负责人") or "未登记",
                        "生效时间": row.get("生效时间"),
                    })

            review_rows = store.rows("human_review")
            if review_ids is not None:
                wanted = set(review_ids)
                targets = [r for r in review_rows if r.get("id") in wanted]
                found = {r.get("id") for r in targets}
                missing = sorted(i for i in wanted if i not in found)
                if missing:
                    return None, f"复核记录不存在：{', '.join(str(i) for i in missing)}"
            else:
                targets = [
                    r for r in review_rows
                    if "低置信度" in str(r.get("修正原因", "")) or r.get("来源") == "低置信度自动转复核"
                ]

            items = [self._build_review_item(r) for r in targets]
            order_id = max((int(r.get("id", 0)) for r in rows), default=0) + 1
            order = {
                "id": order_id,
                "登记编号": f"RECO-{order_id:04d}",
                "status": "已受理",
                "operator": operator or "管理员",
                "reason": reason or "恢复异常阈值并纠正误转人工",
                "created_at": _now(),
                "executed_at": "",
                "execution_count": 0,          # 重试只记一次：真正执行才 +1
                "abnormal_configs": abnormal_configs,
                "items": items,
                "threshold_actions": [],       # 实际执行后的阈值处置留痕
                "audit_trail": [{"at": _now(), "event": "恢复单已受理", "operator": operator or "管理员"}],
            }
            rows.append(order)
            return order, f"恢复单 {order['登记编号']} 已受理，列出来源 {len(items)} 笔复核"

    def list_orders(self) -> list[dict[str, Any]]:
        return list(store.rows(RECOVERY_MODULE))

    def get_order(self, order_id: int) -> dict[str, Any] | None:
        return store.find(RECOVERY_MODULE, order_id)

    # ------------------------------------------------------------------
    # 恢复执行（幂等：重试只记一次，不覆盖人工新发布的有效门槛）
    # ------------------------------------------------------------------
    def execute_order(self, order_id: int) -> tuple[dict[str, Any] | None, str]:
        # 阶段一：在恢复单事务内完成判定，生成阈值处置计划与待纠正清单。
        # 其他模块（threshold/human_review）只能读不能写，写入放到各自事务里，
        # 避免跨模块改动被静默丢弃。
        with store.edit(RECOVERY_MODULE):
            order = store.find(RECOVERY_MODULE, order_id)
            if order is None:
                return None, f"恢复单 {order_id} 不存在"
            if order.get("status") == "已执行":
                # 重试：不再重复处置、不重复计数，直接回传既有结果。
                return order, f"恢复单 {order['登记编号']} 已执行过，本次重试不重复记录"

            valid_params = set(self.threshold_service.VALID_PARAMS)
            threshold_plan: list[dict[str, Any]] = []
            for row in store.rows("threshold"):
                param = str(row.get("参数名称", ""))
                if param not in valid_params:
                    continue
                if row.get("status") != "已确认" or not is_abnormal_value(param, row.get("当前阈值")):
                    continue
                last_valid = self._last_valid_confirmed(param)
                threshold_plan.append({
                    "abnormal_id": row.get("id"),
                    "参数名称": param,
                    "原异常值": str(row.get("当前阈值")),
                    "restore_id": last_valid.get("id") if last_valid is not None else None,
                    "恢复值": last_valid.get("当前阈值") if last_valid is not None
                    else DEFAULT_THRESHOLDS.get(param),
                    "处置": ("恢复最近一次合法确认" if last_valid is not None else "暂用内置默认值"),
                    "说明": ("" if last_valid is not None
                            else "没有以前的合法确认可查，已暂用既有默认值"),
                })

            # 人工在同一时段明确发布的有效门槛：只要当前已确认值合法就绝不动它。
            for param in PROBABILITY_PARAMS:
                confirmed = [
                    r for r in store.rows("threshold")
                    if r.get("参数名称") == param and r.get("status") == "已确认"
                ]
                if confirmed and not is_abnormal_value(param, confirmed[0].get("当前阈值")):
                    threshold_plan.append({
                        "abnormal_id": None,
                        "参数名称": param,
                        "处置": "保留人工发布的有效门槛",
                        "当前值": confirmed[0].get("当前阈值"),
                        "配置id": confirmed[0].get("id"),
                    })

            # 判定每笔复核的处置；真正的 human_review 写入在事务外执行。
            review_rows = store.rows("human_review")
            review_by_id = {r.get("id"): r for r in review_rows}
            to_correct: list[int] = []
            for item in order.get("items", []):
                review = review_by_id.get(item["review_id"])
                if review is None:
                    item["state"] = ITEM_SKIPPED
                    item["note"] = "复核记录已不存在，跳过"
                    continue
                if item.get("corrected"):
                    item["state"] = ITEM_CORRECTED
                    continue
                if not self._review_verifiable(review):
                    item["state"] = ITEM_VERIFY_ONLY
                    continue
                if review.get("接手状态") in ("接手申请待受理", "已接手") or not self._review_open(review):
                    # 坐席已接手或已有在办申请：保留在办复核及其原关联。
                    item["state"] = ITEM_CLAIMED
                    item["note"] = "在办复核继续保有原关联，恢复单不改动"
                    continue
                to_correct.append(item["review_id"])
                item["state"] = ITEM_CORRECTED
                item["corrected"] = True
                item["note"] = "误转已纠正，咨询退出人工复核列表"

            order_snapshot = {"登记编号": order["登记编号"]}
            order["threshold_actions"] = threshold_plan
            order["status"] = "已执行"
            order["executed_at"] = _now()
            order["execution_count"] = 1
            order["audit_trail"].append({"at": _now(), "event": "恢复执行完成", "actions": threshold_plan})

        # 阶段二：在 threshold 自己的事务里撤回异常行/恢复合法行（原值保留备查）。
        if threshold_plan:
            with store.edit("threshold"):
                for step in threshold_plan:
                    abnormal_id = step.get("abnormal_id")
                    if abnormal_id is None:
                        continue
                    target = store.find("threshold", abnormal_id)
                    # 事务开启期间数据可能变化，重新校验仍是异常已确认行才撤回。
                    if (target is not None and target.get("status") == "已确认"
                            and is_abnormal_value(step["参数名称"], target.get("当前阈值"))):
                        target["status"] = "已撤回"
                        target["pending"] = False
                        target["abnormal"] = True
                        target["恢复说明"] = "异常阈值恢复单撤回，原值保留备查"
                    restore_id = step.get("restore_id")
                    if restore_id is not None:
                        restored = store.find("threshold", restore_id)
                        if restored is not None and restored.get("status") != "已确认":
                            restored["status"] = "已确认"
                            restored["pending"] = False

        # 阶段三：在 human_review 自己的事务里纠正无人接手的误转（不回改旧模型结果）。
        for review_id in to_correct:
            with store.edit("human_review"):
                review = store.find("human_review", review_id)
                if review is not None and self._review_open(review):
                    self._correct_review(review, order_snapshot)
        return order, f"恢复单 {order['登记编号']} 执行完成"

    def _last_valid_confirmed(self, param: str) -> dict[str, Any] | None:
        """最近一次合法的历史确认行（当前已撤回但原值合法）。"""
        candidates = [
            row for row in store.rows("threshold")
            if row.get("参数名称") == param and not is_abnormal_value(param, row.get("当前阈值"))
        ]
        # id 越大越新；排除当前仍是已确认的（那是人工新发布的有效门槛，不能重复动）。
        candidates = [r for r in candidates if r.get("status") != "已确认"]
        return max(candidates, key=lambda r: int(r.get("id", 0)), default=None)

    @staticmethod
    def _correct_review(review: dict[str, Any], order: dict[str, Any]) -> None:
        """纠正一笔无人接手的误转复核：标记纠正但保留全部历史字段，不回改旧模型结果。"""
        review["误转纠正状态"] = f"由恢复单 {order['登记编号']} 纠正"
        review["纠正时间"] = _now()
        review["接手状态"] = "误转已纠正"
        review["status"] = "已撤回"
        review["pending"] = False
        review["备注说明"] = (
            f"{review.get('备注说明', '')} | 异常阈值误转，经恢复单{order['登记编号']}纠正退出人工复核"
        ).strip(" |")

    # ------------------------------------------------------------------
    # 坐席接手申请：先拿编号，结果可再核对
    # ------------------------------------------------------------------
    def request_claim(self, review_id: int, agent: str) -> tuple[dict[str, Any] | None, str]:
        """坐席从人工复核提交接手请求，立即返回申请编号；办理资格暂留给本次申请。"""
        review = store.find("human_review", review_id)
        if review is None:
            return None, f"复核记录 {review_id} 不存在"

        # 已被恢复单纠正：申请直接落到「误转已纠正」，坐席据此自查。
        if review.get("误转纠正状态") or review.get("接手状态") == "误转已纠正":
            with store.edit(CLAIM_MODULE):
                claim = self._append_claim(review_id, agent, CLAIM_SUPERSEDED,
                                           "本次误转已由恢复单纠正，无需接手")
            return claim, "该笔误转已纠正，申请编号已生成备查"

        if not self._review_open(review):
            with store.edit(CLAIM_MODULE):
                claim = self._append_claim(review_id, agent, ITEM_CLAIMED, "复核已在办，暂留申请资格")
            return claim, "该复核已在办，申请编号已生成备查"

        # 开放状态：受理申请并暂留办理资格（复核保持待接手，等待坐席再核对/受理）。
        with store.edit(CLAIM_MODULE):
            claim = self._append_claim(review_id, agent, CLAIM_PENDING, "申请已受理，办理资格暂留")
        # 复核状态在 human_review 模块单独落库，恢复单据此把该笔识别为在办、不再自动纠正。
        with store.edit("human_review"):
            target = store.find("human_review", review_id)
            if target is not None and self._review_open(target):
                target["接手状态"] = "接手申请待受理"
        return claim, "接手申请已提交，凭申请编号可再核对办理结果"

    def _append_claim(self, review_id: int, agent: str, state: str, note: str) -> dict[str, Any]:
        rows = store.rows(CLAIM_MODULE)
        claim_id = max((int(r.get("id", 0)) for r in rows), default=0) + 1
        claim = {
            "id": claim_id,
            "申请编号": f"CLAI-{claim_id:04d}",
            "review_id": review_id,
            "agent": agent or "坐席",
            "state": state,
            "note": note,
            "created_at": _now(),
        }
        rows.append(claim)
        return claim

    def resolve_claim(self, claim_id: int) -> dict[str, Any] | None:
        """坐席凭申请编号核对：可接手，还是本次误转已纠正。"""
        with store.edit(CLAIM_MODULE):
            claim = store.find(CLAIM_MODULE, claim_id)
            if claim is None:
                return None
            review = store.find("human_review", claim["review_id"])
            if review is None:
                claim["state"] = "复核不存在"
                return claim

            if review.get("误转纠正状态") or review.get("接手状态") == "误转已纠正":
                claim["state"] = CLAIM_SUPERSEDED
                claim["note"] = "本次误转已纠正"
                return claim

            will_approve = claim.get("state") == CLAIM_PENDING and self._review_open(review)
            if will_approve:
                # 恢复端把办理资格留给这次申请：坐席再核对时确认可接手。
                claim["state"] = CLAIM_APPROVED
                claim["resolved_at"] = _now()
            else:
                claim["state"] = claim.get("state") or ITEM_CLAIMED

        # 接手结果落在 human_review 模块单独持久化，保留复核原有关联。
        if will_approve:
            with store.edit("human_review"):
                target = store.find("human_review", claim["review_id"])
                if target is not None and self._review_open(target):
                    target["接手状态"] = "已接手"
                    target["复核人"] = target.get("复核人") or claim.get("agent", "")
        return claim

    def list_claims(self, review_id: int | None = None) -> list[dict[str, Any]]:
        rows = store.rows(CLAIM_MODULE)
        if review_id is None:
            return list(rows)
        return [r for r in rows if r.get("review_id") == review_id]
