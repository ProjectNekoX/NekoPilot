"""Action risk classification, execution budgets, and safety policies for GUI Agent automation."""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, Field

RiskLevel = Literal["LOW", "MEDIUM", "HIGH", "IRREVERSIBLE"]

_IRREVERSIBLE_TEXT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(支付|付款|立即支付|确认支付|结算|下单|购买|转账|充值|pay\s*now|checkout|place\s*order|purchase|transfer)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(永久删除|彻底删除|确认删除|清空回收站|格式化|卸载|删除|delete|remove\s*permanently|erase|format|uninstall|wipe)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(发送|群发|发布|提交订单|确认提交|提交|send|publish|post\s*now|submit|confirm\s*send)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(关机|重启电脑|注销|shutdown|reboot|sign\s*out|log\s*off)",
        re.IGNORECASE,
    ),
)

_HIGH_RISK_TEXT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(覆盖|替换|重置|恢复出厂|清空|权限|管理员|overwrite|replace\s*all|reset|factory\s*reset|clear\s*all|elevate|admin)",
        re.IGNORECASE,
    ),
)

_HIGH_RISK_ACTION_KINDS: frozenset[str] = frozenset(
    {
        "fs_delete",
        "app_close",
        "window_close",
        "submit",
        "send",
    }
)

_LOW_RISK_ACTION_KINDS: frozenset[str] = frozenset(
    {
        "observe",
        "snapshot",
        "wait",
        "sleep",
        "wait_for_window",
        "wait_for_text",
        "focus_window",
        "noop",
        "checkpoint",
        "verify",
    }
)

_DANGEROUS_KEY_COMBOS: tuple[frozenset[str], ...] = (
    frozenset({"shift", "delete"}),
    frozenset({"shift", "del"}),
    frozenset({"alt", "f4"}),
    frozenset({"ctrl", "enter"}),
)


class ExecutionBudget(BaseModel):
    """Hard upper bounds preventing unbounded retries, replans, or runaway loops."""

    max_steps: int = Field(default=30, ge=1, le=50)
    max_total_recoveries: int = Field(default=6, ge=0, le=20)
    max_recoveries_per_step: int = Field(default=2, ge=0, le=5)
    max_replans: int = Field(default=3, ge=0, le=10)
    max_duration_sec: float = Field(default=300.0, ge=5.0, le=1800.0)
    max_vision_calls: int = Field(default=5, ge=0, le=20)


class RiskAssessment(BaseModel):
    """Structured outcome of evaluating an agent step's operational risk."""

    risk_level: RiskLevel = "LOW"
    irreversible: bool = False
    requires_confirmation: bool = False
    reasons: list[str] = Field(default_factory=list)


class ActionRiskEvaluator:
    """Classifies GUI Agent steps into risk tiers and enforces confirmation gates on irreversible actions."""

    def evaluate(
        self,
        *,
        action_kind: str,
        name: str = "",
        intent: str = "",
        target: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        declared_irreversible: bool = False,
        declared_risk: str = "",
    ) -> RiskAssessment:
        kind = (action_kind or "").strip().lower()
        t = target if isinstance(target, dict) else {}
        p = params if isinstance(params, dict) else {}

        reasons: list[str] = []
        risk: RiskLevel = "LOW" if kind in _LOW_RISK_ACTION_KINDS else "MEDIUM"
        irreversible = bool(declared_irreversible)
        if declared_irreversible:
            risk = "IRREVERSIBLE"
            reasons.append("Step explicitly marked irreversible.")

        if kind in _HIGH_RISK_ACTION_KINDS:
            risk = "IRREVERSIBLE"
            irreversible = True
            reasons.append(f"Action kind '{kind}' is inherently high-impact/irreversible.")

        if kind == "app_launch" and bool(p.get("elevate")):
            risk = "IRREVERSIBLE"
            irreversible = True
            reasons.append("Elevated (administrator) application launch requires explicit confirmation.")

        if kind == "window_manage" and str(p.get("action") or p.get("operation") or "").strip().lower() == "close":
            risk = "HIGH"
            reasons.append("Closing a desktop window may discard unsaved user work.")

        # Inspect keys/hotkeys for dangerous combos (e.g., Shift+Del, Alt+F4, Ctrl+Enter send)
        raw_keys = p.get("keys")
        if isinstance(raw_keys, list) and raw_keys:
            norm_keys = frozenset(str(k).strip().lower() for k in raw_keys if str(k).strip())
            for combo in _DANGEROUS_KEY_COMBOS:
                if combo.issubset(norm_keys):
                    risk = "IRREVERSIBLE"
                    irreversible = True
                    reasons.append(f"Hotkey combination {sorted(combo)} can trigger destructive or send actions.")
                    break

        # Inspect semantic text signals across target labels, intent, and step name
        semantic_chunks = [
            str(name or ""),
            str(intent or ""),
            str(t.get("text") or ""),
            str(t.get("automation_id") or ""),
            str(p.get("query") or ""),
        ]
        # Avoid flagging harmless read-only waits/observations just because a word appears in intent
        if kind not in _LOW_RISK_ACTION_KINDS:
            combined = " ".join(c for c in semantic_chunks if c.strip())
            for pat in _IRREVERSIBLE_TEXT_PATTERNS:
                m = pat.search(combined)
                if m:
                    risk = "IRREVERSIBLE"
                    irreversible = True
                    reasons.append(f"Matched irreversible action keyword '{m.group(0)}'.")
                    break
            if risk != "IRREVERSIBLE":
                for pat in _HIGH_RISK_TEXT_PATTERNS:
                    m = pat.search(combined)
                    if m:
                        risk = "HIGH"
                        reasons.append(f"Matched high-risk action keyword '{m.group(0)}'.")
                        break

        # Respect explicit higher declared risk
        order = {"LOW": 0, "MEDIUM": 1, "HIGH": 2, "IRREVERSIBLE": 3}
        decl = (declared_risk or "").strip().upper()
        if decl in order and order[decl] > order[risk]:
            risk = decl  # type: ignore[assignment]
            if risk == "IRREVERSIBLE":
                irreversible = True

        requires_confirmation = irreversible or risk in ("HIGH", "IRREVERSIBLE")
        return RiskAssessment(
            risk_level=risk,
            irreversible=irreversible,
            requires_confirmation=requires_confirmation,
            reasons=reasons,
        )
