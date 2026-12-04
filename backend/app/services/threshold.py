"""阈值配置领域服务。

职责：
- 管理意图预测置信度阈值等动态参数，配置变更影响分类精度和流程路由；
- 写入时强校验：min_confidence / confidence_margin 只接受 0~1 的有限数字，
  拒绝 nan、inf 等异常值，拒绝写入时不触碰既有有效配置；
- 读取时净化历史异常数据：已确认行若残留 nan/inf 等非法值，按默认值暂代，
  保证查询接口和判停分流不再被异常值带偏，同时保留异常记录用于审计回查。
"""
from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

from app.services.base import BaseModuleService
from app.store import store

# 判停相关参数只接受 0~1 的有限数字。
PROBABILITY_PARAMS = ("min_confidence", "confidence_margin")

# 未配置或有效配置不可用时暂用的内置默认值；与意图预测判停口径保持一致。
DEFAULT_THRESHOLDS: dict[str, float] = {
    "min_confidence": 0.15,
    "confidence_margin": 0.05,
}


def parse_finite(value: Any) -> float | None:
    """把入参解析为有限浮点数；nan、inf、非数值一律返回 None。"""
    if isinstance(value, bool):
        # bool 是 int 的子类，语义上不是阈值数字，显式拒绝。
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def validate_threshold(param_name: str, raw_value: Any) -> tuple[float | None, str | None]:
    """校验单个阈值入参，返回 (有限值, 错误说明)。"""
    number = parse_finite(raw_value)
    if number is None:
        return None, "当前阈值需为有限数字，不接受 nan、inf 等异常值"
    if param_name in PROBABILITY_PARAMS and not 0.0 <= number <= 1.0:
        return None, f"{param_name} 只接受 0 到 1 之间的数字"
    return number, None


def is_abnormal_value(param_name: str, raw_value: Any) -> bool:
    """判断存量记录里的阈值是否为非法残留（nan/inf 或越界）。"""
    number = parse_finite(raw_value)
    if number is None:
        return True
    if param_name in PROBABILITY_PARAMS and not 0.0 <= number <= 1.0:
        return True
    return False


class ThresholdService(BaseModuleService):
    MODULE = "threshold"
    ENTITY = "配置参数"
    OPERATION_TERM = "更新阈值"
    ACTION_HOLD = None
    LIST_FIELDS = ["参数名称", "当前阈值", "生效时间", "调整原因", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["参数名称", "当前阈值", "生效时间"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"更新阈值": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    VALID_PARAMS = ["min_confidence", "confidence_margin", "sla_first_response", "sla_resolution",
                    "max_batch_size", "quality_sample_rate"]

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        missing = [f for f in self.REQUIRED_FIELDS if not str(values.get(f) or "").strip()]
        if missing:
            return None, missing

        param_name = str(values.get("参数名称", ""))
        if param_name not in self.VALID_PARAMS:
            return None, [f"参数名称需为: {', '.join(self.VALID_PARAMS)}"]

        # 强校验：异常值在入口就被拒绝，既有有效配置和诊断入口不受影响。
        _number, error = validate_threshold(param_name, values.get("当前阈值"))
        if error:
            return None, [error]

        rows = store.rows(self.MODULE)
        entry = {"id": max((int(row.get("id", 0)) for row in rows), default=0) + 1}
        entry.update({field: values.get(field) for field in self.LIST_FIELDS})
        entry["生效时间"] = entry.get("生效时间") or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
        entry["登记编号"] = entry.get("登记编号") or f"THRE-{entry['id']:04d}"
        entry["status"] = self.STATUS_ORDER[0]
        entry["pending"] = True
        entry["abnormal"] = False
        rows.append(entry)
        return entry, []

    def _run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不在可执行范围内"

        if action == "更新阈值":
            # 动作生效前再次校验，防止绕过登记入口直接把异常值推成已确认。
            _number, error = validate_threshold(
                str(entry.get("参数名称", "")), entry.get("当前阈值"))
            if error:
                return None, error

            # 先撤回同参数名的其他已确认配置
            param_name = entry.get("参数名称", "")
            for row in store.rows(self.MODULE):
                if (row.get("id") != entry_id
                        and row.get("参数名称") == param_name
                        and row.get("status") == "已确认"):
                    row["status"] = "已撤回"
                    row["pending"] = False

            entry["生效时间"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
            entry["status"] = "已确认"
            entry["pending"] = False
            entry["abnormal"] = False
            return entry, f"{self.ENTITY}「{param_name}」已更新为{entry.get('当前阈值')}"

        entry["status"] = target
        entry["pending"] = target not in ("已确认", self.STATUS_ORDER[-1])
        entry["abnormal"] = action in self.NEGATIVE_ACTIONS
        return entry, f"{self.ENTITY}已{action}"

    def _confirmed_rows(self, param_name: str) -> list[dict[str, Any]]:
        return [
            row for row in store.rows(self.MODULE)
            if row.get("参数名称") == param_name and row.get("status") == "已确认"
        ]

    def get_effective_threshold(self, param_name: str) -> float | None:
        """获取当前已确认且合法的有限阈值；无有效配置时返回 None，由调用方决定默认值。"""
        for row in self._confirmed_rows(param_name):
            number = parse_finite(row.get("当前阈值"))
            if number is None:
                continue
            if param_name in PROBABILITY_PARAMS and not 0.0 <= number <= 1.0:
                continue
            return number
        return None

    def resolve_threshold(self, param_name: str) -> dict[str, Any]:
        """判停口径：返回有效阈值及其来源说明，异常残留时暂用内置默认值。"""
        default = DEFAULT_THRESHOLDS.get(param_name)
        for row in self._confirmed_rows(param_name):
            number = parse_finite(row.get("当前阈值"))
            valid = (
                number is not None
                and (param_name not in PROBABILITY_PARAMS or 0.0 <= number <= 1.0)
            )
            if valid:
                return {
                    "param": param_name,
                    "value": number,
                    "source": "已确认配置",
                    "config_id": row.get("id"),
                    "登记编号": row.get("登记编号"),
                    "负责人": row.get("负责人"),
                    "生效时间": row.get("生效时间"),
                    "fell_back_to_default": False,
                }
            # 已确认行残留异常值：记录异常但不采用，继续找更早的合法行。
        if default is None:
            return {
                "param": param_name,
                "value": None,
                "source": "无内置默认值",
                "config_id": None,
                "fell_back_to_default": False,
            }
        return {
            "param": param_name,
            "value": default,
            "source": "内置默认值",
            "config_id": None,
            "fell_back_to_default": True,
            "note": "没有以前的合法确认可查，已暂用既有默认值",
        }

    def get_all_thresholds(self) -> dict[str, float]:
        """获取所有当前有效（有限、合法）的参数阈值，保证 JSON 可序列化。"""
        thresholds: dict[str, float] = {}
        for param in self.VALID_PARAMS:
            value = self.get_effective_threshold(param)
            if value is not None:
                thresholds[param] = value
        return thresholds

    def diagnose(self) -> dict[str, Any]:
        """阈值诊断：异常残留、有效来源、审计线索和满分误判原因，全部可回查。"""
        items: list[dict[str, Any]] = []
        abnormal_rows: list[dict[str, Any]] = []
        for param in self.VALID_PARAMS:
            confirmed = self._confirmed_rows(param)
            param_abnormal = [
                row for row in confirmed
                if is_abnormal_value(param, row.get("当前阈值"))
            ]
            abnormal_rows.extend(param_abnormal)
            resolved = self.resolve_threshold(param)
            items.append({
                "param": param,
                "effective_value": resolved["value"],
                "source": resolved["source"],
                "fell_back_to_default": resolved["fell_back_to_default"],
                "config_id": resolved.get("config_id"),
                "登记编号": resolved.get("登记编号"),
                "负责人": resolved.get("负责人"),
                "生效时间": resolved.get("生效时间"),
                "note": resolved.get("note"),
                "has_abnormal_residue": bool(param_abnormal),
            })

        # 存量异常记录仍可回查谁更新过：保留原行，只做只读标注。
        abnormal_audit = [
            {
                "id": row.get("id"),
                "登记编号": row.get("登记编号"),
                "参数名称": row.get("参数名称"),
                "异常阈值": str(row.get("当前阈值")),
                "负责人": row.get("负责人") or "未登记",
                "生效时间": row.get("生效时间"),
                "调整原因": row.get("调整原因"),
                "status": row.get("status"),
            }
            for row in abnormal_rows
        ]

        probability_residue = [
            row for row in abnormal_rows
            if row.get("参数名称") in PROBABILITY_PARAMS
        ]
        return {
            "thresholds": items,
            "defaults": dict(DEFAULT_THRESHOLDS),
            "abnormal_count": len(abnormal_audit),
            "abnormal_records": abnormal_audit,
            "full_score_explanation": (
                "已确认阈值残留 nan/inf 时，score >= nan 等比较恒为 False，"
                "即使置信度为 1.0 的满分预测也会被判成低置信度并转入人工复核；"
                "系统不会回改旧模型结果，仅在新判停中暂用默认值，异常原值保留备查。"
                if probability_residue else
                "当前判停参数无异常残留，满分预测不会被显示为低置信度。"
            ),
        }
