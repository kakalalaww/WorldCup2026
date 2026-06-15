"""
Risk profile configuration for the World Cup betting workflow.

The profile is deliberately applied at runtime to the existing Bankroll,
ValueDetector and PickGenerator instances.  This keeps the model logic
unchanged while making stake sizing / filters explicit and reversible.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple


DEFAULT_PROFILE_NAME = "aggressive"
VISIBLE_PROFILE_NAMES = ("conservative", "balanced", "aggressive")


@dataclass(frozen=True)
class RiskProfile:
    """One complete risk-style preset."""

    name: str
    label: str
    description: str
    bankroll: Dict[str, Any] = field(default_factory=dict)
    detector: Dict[str, Any] = field(default_factory=dict)
    generator: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AppliedRiskProfile:
    """Result of resolving and applying a profile."""

    requested_name: str
    effective_name: str
    profile: RiskProfile
    notes: Tuple[str, ...] = ()


# Conservative is the current calibrated behaviour before the workspace switch.
CONSERVATIVE = RiskProfile(
    name="conservative",
    label="Conservative / capital-preservation",
    description="当前升级后的保守模式：强收缩、强高赔折扣、少下单。",
    bankroll={
        "KELLY_BASE": 0.15,
        "KELLY_MAX": 0.40,
        "KELLY_EDGE_SCALE": 0.08,
        "UNCERTAINTY_N_EFF": 128,
        "UNCERTAINTY_MIN_DISCOUNT": 0.25,
        "MAX_BET_PCT_HIGH": 0.06,
        "MAX_BET_PCT_MEDIUM": 0.04,
        "MAX_BET_PCT_LOW": 0.02,
        "MAX_ABSOLUTE_BET": 120.0,
        "MIN_BET": 10.0,
        "MIN_EDGE": 0.02,
        "MAX_DAILY_EXPOSURE": 0.12,
        "MAX_DAILY_EXPOSURE_DRAWDOWN": 0.08,
        "EMERGENCY_MAX_BET_PCT": 0.02,
        "EMERGENCY_MAX_DAILY": 0.05,
        "MAX_TOTAL_PENDING_EXPOSURE": 0.30,
        "MAX_TOTAL_PENDING_EXPOSURE_DRAWDOWN": 0.20,
        "EMERGENCY_MAX_TOTAL_PENDING": 0.10,
        "MAX_MATCH_EXPOSURE": 0.10,
    },
    detector={
        "MARKET_MIN_EDGE": {
            "1X2": 0.020,
            "over_under": 0.025,
            "btts": 0.030,
            "asian_handicap": 0.015,
        },
        "SHRINKAGE_WEIGHT": 0.35,
        "SHRINKAGE_PRIOR_STRENGTH": 40,
        "EDGE_MIN_SNR": 1.5,
        "REQUIRE_SIGNIFICANT_EDGE": False,
        "MAX_PROB_GAP_HIGH_ODDS": 0.12,
        "LONGSHOT_ODDS": 4.0,
        "LONGSHOT_STAKE_MULT": 0.50,
        "EXTREME_LONGSHOT_STAKE_MULT": 0.30,
        "EDGE_NOT_SIGNIFICANT_STAKE_MULT": 0.70,
        "ELO_LONGSHOT_STAKE_MULT": 0.50,
        "ELO_LONGSHOT_THRESHOLD": 120,
        "LONGSHOT_MAX_CONFIDENCE": "low",
        "EXTREME_LONGSHOT_MAX_CONFIDENCE": "low",
        "ULTRA_LONGSHOT_ODDS": 10.0,
        "ULTRA_LONGSHOT_STAKE_MULT": 0.12,
        "ULTRA_LONGSHOT_MAX_CONFIDENCE": "low",
        "WEAK_CI_MAX_CONFIDENCE": "medium",
    },
    generator={
        "MAX_MATCH_EXPOSURE_PCT": 0.10,
    },
)


BALANCED = RiskProfile(
    name="balanced",
    label="Balanced / moderate growth",
    description="折中模式：比保守更敢给仓位，但仍限制高赔和模型-市场分歧。",
    bankroll={
        "KELLY_BASE": 0.20,
        "KELLY_MAX": 0.48,
        "KELLY_EDGE_SCALE": 0.07,
        "UNCERTAINTY_N_EFF": 112,
        "UNCERTAINTY_MIN_DISCOUNT": 0.30,
        "MAX_BET_PCT_HIGH": 0.07,
        "MAX_BET_PCT_MEDIUM": 0.045,
        "MAX_BET_PCT_LOW": 0.025,
        "MAX_ABSOLUTE_BET": 150.0,
        "MIN_BET": 10.0,
        "MIN_EDGE": 0.018,
        "MAX_DAILY_EXPOSURE": 0.15,
        "MAX_DAILY_EXPOSURE_DRAWDOWN": 0.10,
        "EMERGENCY_MAX_BET_PCT": 0.025,
        "EMERGENCY_MAX_DAILY": 0.06,
        "MAX_TOTAL_PENDING_EXPOSURE": 0.40,
        "MAX_TOTAL_PENDING_EXPOSURE_DRAWDOWN": 0.25,
        "EMERGENCY_MAX_TOTAL_PENDING": 0.12,
        "MAX_MATCH_EXPOSURE": 0.12,
    },
    detector={
        "MARKET_MIN_EDGE": {
            "1X2": 0.018,
            "over_under": 0.023,
            "btts": 0.028,
            "asian_handicap": 0.014,
        },
        "SHRINKAGE_WEIGHT": 0.30,
        "SHRINKAGE_PRIOR_STRENGTH": 35,
        "EDGE_MIN_SNR": 1.35,
        "REQUIRE_SIGNIFICANT_EDGE": False,
        "MAX_PROB_GAP_HIGH_ODDS": 0.13,
        "LONGSHOT_ODDS": 4.0,
        "LONGSHOT_STAKE_MULT": 0.62,
        "EXTREME_LONGSHOT_STAKE_MULT": 0.38,
        "ULTRA_LONGSHOT_ODDS": 10.0,
        "ULTRA_LONGSHOT_STAKE_MULT": 0.18,
        "EDGE_NOT_SIGNIFICANT_STAKE_MULT": 0.78,
        "ELO_LONGSHOT_STAKE_MULT": 0.60,
        "ELO_LONGSHOT_THRESHOLD": 130,
        "LONGSHOT_MAX_CONFIDENCE": "medium",
        "EXTREME_LONGSHOT_MAX_CONFIDENCE": "low",
        "ULTRA_LONGSHOT_MAX_CONFIDENCE": "low",
        "WEAK_CI_MAX_CONFIDENCE": "medium",
    },
    generator={
        "MAX_MATCH_EXPOSURE_PCT": 0.12,
    },
)


AGGRESSIVE = RiskProfile(
    name="aggressive",
    label="Aggressive / value-growth",
    description=(
        "当前工作区默认模式：提高模型权重和 Kelly 分数，放宽高赔折扣，"
        "但仍保留总待定曝险、单场曝险和回撤自动降级。"
    ),
    bankroll={
        "KELLY_BASE": 0.25,
        "KELLY_MAX": 0.55,
        "KELLY_EDGE_SCALE": 0.05,          # 更低=Edge→Kelly映射更陡 (¥5000适配)
        "UNCERTAINTY_N_EFF": 96,
        "UNCERTAINTY_MIN_DISCOUNT": 0.35,
        "MAX_BET_PCT_HIGH": 0.10,          # ¥500→574@¥5742 (受¥350硬上限约束)
        "MAX_BET_PCT_MEDIUM": 0.06,        # ¥300→344
        "MAX_BET_PCT_LOW": 0.04,           # ¥200→230
        "MAX_ABSOLUTE_BET": 350.0,         # ¥2000→¥5000: 180×2.5=450, 取350留缓冲
        "MIN_BET": 10.0,
        "MIN_EDGE": 0.015,
        "MAX_DAILY_EXPOSURE": 0.22,        # ¥5000×22% = ¥1,100/day
        "MAX_DAILY_EXPOSURE_DRAWDOWN": 0.15,
        "EMERGENCY_MAX_BET_PCT": 0.04,
        "EMERGENCY_MAX_DAILY": 0.10,
        "MAX_TOTAL_PENDING_EXPOSURE": 0.60,
        "MAX_TOTAL_PENDING_EXPOSURE_DRAWDOWN": 0.38,
        "EMERGENCY_MAX_TOTAL_PENDING": 0.18,
        "MAX_MATCH_EXPOSURE": 0.18,        # 单场最大曝险 ¥900+
    },
    detector={
        "MARKET_MIN_EDGE": {
            "1X2": 0.015,
            "over_under": 0.020,
            "btts": 0.025,
            "asian_handicap": 0.012,
        },
        "SHRINKAGE_WEIGHT": 0.25,
        "SHRINKAGE_PRIOR_STRENGTH": 30,
        "EDGE_MIN_SNR": 1.20,
        "REQUIRE_SIGNIFICANT_EDGE": False,
        "MAX_PROB_GAP_HIGH_ODDS": 0.12,
        "LONGSHOT_ODDS": 4.0,
        "LONGSHOT_STAKE_MULT": 0.85,            # ¥5000适配: 0.75→0.85
        "EXTREME_LONGSHOT_STAKE_MULT": 0.55,   # 0.45→0.55
        "ULTRA_LONGSHOT_ODDS": 10.0,
        "ULTRA_LONGSHOT_STAKE_MULT": 0.30,     # 0.22→0.30
        "EDGE_NOT_SIGNIFICANT_STAKE_MULT": 0.85,
        "ELO_LONGSHOT_STAKE_MULT": 0.75,       # 0.70→0.75
        "ELO_LONGSHOT_THRESHOLD": 140,
        "LONGSHOT_MAX_CONFIDENCE": "medium",   # 允许长赔上medium
        "EXTREME_LONGSHOT_MAX_CONFIDENCE": "medium",  # low→medium (¥5000缓冲)
        "ULTRA_LONGSHOT_MAX_CONFIDENCE": "low",
        "WEAK_CI_MAX_CONFIDENCE": "medium",
    },
    generator={
        "MAX_MATCH_EXPOSURE_PCT": 0.15,
    },
)


PAUSED = RiskProfile(
    name="paused",
    label="Paused / drawdown-protection",
    description="资金低于硬阈值时的保护模式：暂停新增订单，只复盘和结算。",
    bankroll={
        "KELLY_BASE": 0.0,
        "KELLY_MAX": 0.0,
        "MAX_BET_PCT_HIGH": 0.0,
        "MAX_BET_PCT_MEDIUM": 0.0,
        "MAX_BET_PCT_LOW": 0.0,
        "MAX_ABSOLUTE_BET": 0.0,
        "MAX_DAILY_EXPOSURE": 0.0,
        "MAX_DAILY_EXPOSURE_DRAWDOWN": 0.0,
        "EMERGENCY_MAX_BET_PCT": 0.0,
        "EMERGENCY_MAX_DAILY": 0.0,
        "MAX_TOTAL_PENDING_EXPOSURE": 0.0,
        "MAX_TOTAL_PENDING_EXPOSURE_DRAWDOWN": 0.0,
        "EMERGENCY_MAX_TOTAL_PENDING": 0.0,
        "MAX_MATCH_EXPOSURE": 0.0,
    },
    detector=CONSERVATIVE.detector,
    generator={"MAX_MATCH_EXPOSURE_PCT": 0.0},
)


PROFILES: Dict[str, RiskProfile] = {
    p.name: p for p in (CONSERVATIVE, BALANCED, AGGRESSIVE, PAUSED)
}


def profile_choices() -> Tuple[str, ...]:
    """Visible profile names accepted by the CLI."""
    return VISIBLE_PROFILE_NAMES


def normalize_profile_name(name: Optional[str]) -> str:
    if not name:
        return DEFAULT_PROFILE_NAME
    normalized = str(name).strip().lower().replace("_", "-")
    aliases = {
        "safe": "conservative",
        "保守": "conservative",
        "稳健": "conservative",
        "base": "balanced",
        "normal": "balanced",
        "均衡": "balanced",
        "进取": "aggressive",
        "激进": "aggressive",
        "aggressive": "aggressive",
    }
    return aliases.get(normalized, normalized)


def get_profile(name: Optional[str]) -> RiskProfile:
    normalized = normalize_profile_name(name)
    if normalized not in PROFILES:
        valid = ", ".join(VISIBLE_PROFILE_NAMES)
        raise ValueError(f"Unknown risk profile '{name}'. Valid profiles: {valid}")
    return PROFILES[normalized]


def _read_json(path: str) -> Optional[dict]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None


def load_workspace_profile_name(workspace_root: Optional[str] = None) -> str:
    """Load the workspace default profile.

    Precedence:
      1. WORLDCUP_RISK_PROFILE env var
      2. data/settings.json
      3. .claude/settings.json bettingAgent.riskProfile
      4. DEFAULT_PROFILE_NAME
    """
    env_name = os.environ.get("WORLDCUP_RISK_PROFILE")
    if env_name:
        return normalize_profile_name(env_name)

    root = workspace_root or os.getcwd()
    candidates = [
        os.path.join(root, "data", "settings.json"),
        os.path.join(root, ".claude", "settings.json"),
    ]
    for path in candidates:
        data = _read_json(path)
        if not isinstance(data, dict):
            continue
        for key in ("risk_profile", "riskProfile"):
            if data.get(key):
                return normalize_profile_name(data[key])
        betting_agent = data.get("bettingAgent")
        if isinstance(betting_agent, dict) and betting_agent.get("riskProfile"):
            return normalize_profile_name(betting_agent["riskProfile"])
    return DEFAULT_PROFILE_NAME


def resolve_profile(
    requested_name: Optional[str] = None,
    *,
    bankroll: Any = None,
    workspace_root: Optional[str] = None,
) -> AppliedRiskProfile:
    """Resolve requested profile and enforce drawdown auto-downgrade."""
    requested = normalize_profile_name(
        requested_name or load_workspace_profile_name(workspace_root)
    )
    effective = requested
    notes: List[str] = []

    if bankroll is not None and requested == "aggressive":
        initial = float(getattr(bankroll, "initial_capital", 0.0) or 0.0)
        current = float(getattr(bankroll, "current_capital", 0.0) or 0.0)
        if initial > 0:
            if current < initial * 0.70:
                effective = "paused"
                notes.append(
                    "Aggressive auto-paused: bankroll below 70% of initial capital."
                )
            elif current < initial * 0.80:
                effective = "conservative"
                notes.append(
                    "Aggressive auto-downgraded to conservative: bankroll below 80% of initial capital."
                )

    profile = get_profile(effective)
    return AppliedRiskProfile(
        requested_name=requested,
        effective_name=effective,
        profile=profile,
        notes=tuple(notes),
    )


def _apply_attrs(target: Any, values: Dict[str, Any]) -> None:
    for key, value in values.items():
        # Copy dicts so instance mutation never leaks across profiles/tests.
        if isinstance(value, dict):
            value = dict(value)
        setattr(target, key, value)


def apply_generator_profile(generator: Any, profile: RiskProfile) -> None:
    if generator is not None:
        _apply_attrs(generator, profile.generator)


def apply_risk_profile(
    bankroll: Any,
    detector: Any = None,
    generator: Any = None,
    requested_name: Optional[str] = None,
    *,
    workspace_root: Optional[str] = None,
) -> AppliedRiskProfile:
    """Apply a resolved profile to live system components."""
    applied = resolve_profile(
        requested_name,
        bankroll=bankroll,
        workspace_root=workspace_root,
    )
    profile = applied.profile

    _apply_attrs(bankroll, profile.bankroll)
    setattr(bankroll, "risk_profile_requested", applied.requested_name)
    setattr(bankroll, "risk_profile", applied.effective_name)
    setattr(bankroll, "risk_profile_label", profile.label)
    setattr(bankroll, "risk_profile_notes", list(applied.notes))

    if detector is not None:
        _apply_attrs(detector, profile.detector)
        setattr(detector, "risk_profile", applied.effective_name)

    apply_generator_profile(generator, profile)
    return applied


def describe_profile(applied: AppliedRiskProfile) -> str:
    """Compact one-line description for terminal output."""
    p = applied.profile
    suffix = ""
    if applied.requested_name != applied.effective_name:
        suffix = f" (requested {applied.requested_name})"
    return f"{p.name}{suffix}: {p.label} — {p.description}"
