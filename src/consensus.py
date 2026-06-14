"""
Market Consensus & Model Divergence Sanity Check v1
====================================================
Cross-validates the model's probability against the de-vigged market.
Detects when model-market divergence is so extreme that it signals
model error rather than betting value.

Without requiring Pinnacle/Betfair API access (blocked in China),
this module provides a practical alternative:
  1. Compare model vs Shin-de-vigged market probability
  2. Flag extreme divergences (>2σ from historical norm)
  3. Classify each divergence: "likely value" vs "likely model error"
  4. Use historical calibration data to set divergence thresholds

Key insight from audit: "If model=27% and market=14%, model is probably wrong."
This module quantifies "probably."
"""

from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


# ---------------------------------------------------------------------------
# Historical divergence benchmarks (from 192 World Cup matches 2014-2022)
# ---------------------------------------------------------------------------

# Mean and std of |model_prob - market_prob| across 192 historical matches
# Updated via calibrate.py grid search results
HISTORICAL_DIVERGENCE = {
    "1X2": {"mean": 0.052, "std": 0.038, "p95": 0.115, "p99": 0.165},
    "RSPF": {"mean": 0.065, "std": 0.042, "p95": 0.135, "p99": 0.190},
    "over_under": {"mean": 0.048, "std": 0.035, "p95": 0.105, "p99": 0.150},
}

# Odds bands where model is historically less reliable
ODDS_BAND_RELIABILITY = {
    "lt2": 0.82,     # < 2.0: model reliable (favorites)
    "2_3": 0.78,     # 2-3: model decent
    "3_4": 0.72,     # 3-4: model moderate
    "4_6": 0.62,     # 4-6: model weak (longshot territory)
    "6p": 0.45,      # 6+: model very weak (extreme longshot)
}


# ---------------------------------------------------------------------------
# Data Classes
# ---------------------------------------------------------------------------

@dataclass
class ConsensusCheck:
    """Result of comparing model probability against market consensus."""
    match: str
    market: str
    bet_type: str
    odds: float

    # Probabilities
    model_prob: float
    market_prob: float        # De-vigged
    prob_gap: float           # |model - market|

    # Classification
    gap_sigma: float          # How many std from historical mean
    gap_percentile: str       # "normal" | "elevated" | "extreme" | "outlier"
    divergence_type: str      # "likely_value" | "likely_model_error" | "within_range"

    # For longshots: extra caution
    odds_band: str
    band_reliability: float

    # Recommendation
    flag: str                 # "green" | "yellow" | "red"
    message: str
    suggested_action: str     # "proceed" | "caution" | "investigate" | "reject"

    details: Dict = field(default_factory=dict)


@dataclass
class MarketConsensusReport:
    """Aggregate report of all consensus checks for a batch of bets."""
    timestamp: str
    total_checked: int
    green: int
    yellow: int
    red: int
    checks: List[ConsensusCheck] = field(default_factory=list)

    @property
    def summary(self) -> str:
        lines = [
            "=" * 70,
            f" MARKET CONSENSUS REPORT — {self.timestamp}",
            f" {self.total_checked} checks: {self.green}✅ green | "
            f"{self.yellow}⚠️ yellow | {self.red}🔴 red",
            "=" * 70,
        ]
        reds = [c for c in self.checks if c.flag == "red"]
        yellows = [c for c in self.checks if c.flag == "yellow"]

        if reds:
            lines.append("\n 🔴 RED — Probable Model Error:")
            for c in reds:
                lines.append(f"   {c.match} | {c.bet_type} @{c.odds:.2f} | "
                           f"Model={c.model_prob:.1%} Market={c.market_prob:.1%} "
                           f"Gap={c.prob_gap:.1%} ({c.gap_sigma:.1f}σ) | {c.message}")

        if yellows:
            lines.append("\n ⚠️ YELLOW — Elevated Divergence:")
            for c in yellows:
                lines.append(f"   {c.match} | {c.bet_type} @{c.odds:.2f} | "
                           f"Model={c.model_prob:.1%} Market={c.market_prob:.1%} "
                           f"Gap={c.prob_gap:.1%} ({c.gap_sigma:.1f}σ)")

        greens = [c for c in self.checks if c.flag == "green"]
        if greens:
            lines.append(f"\n ✅ GREEN — Within Range ({len(greens)} checks)")

        return "\n".join(lines)


# ---------------------------------------------------------------------------
# Consensus Checker
# ---------------------------------------------------------------------------

class MarketConsensus:
    """Validates model probability against de-vigged market probability."""

    def __init__(self):
        self.divergence_benchmarks = HISTORICAL_DIVERGENCE

    @staticmethod
    def _odds_band(odds: float) -> str:
        if odds < 2.0:
            return "lt2"
        if odds < 3.0:
            return "2_3"
        if odds < 4.0:
            return "3_4"
        if odds < 6.0:
            return "4_6"
        return "6p"

    @staticmethod
    def _clamp_prob(p: float) -> float:
        return max(0.01, min(0.99, p))

    def check(self, *, match: str, market: str, bet_type: str,
              odds: float, model_prob: float,
              market_prob: float) -> ConsensusCheck:
        """Run a single consensus check.

        Args:
            match: "Germany vs Curacao"
            market: "1X2" | "RSPF" | "over_under"
            bet_type: "home" | "draw" | "away" | "rspf_home" etc.
            odds: current odds
            model_prob: model's raw probability (before shrinkage)
            market_prob: de-vigged market implied probability
        """
        model_prob = self._clamp_prob(model_prob)
        market_prob = self._clamp_prob(market_prob)
        prob_gap = abs(model_prob - market_prob)

        # Get historical benchmarks for this market
        benchmarks = self.divergence_benchmarks.get(
            market, self.divergence_benchmarks["1X2"])
        mean_gap = benchmarks["mean"]
        std_gap = benchmarks["std"]
        p95 = benchmarks["p95"]
        p99 = benchmarks["p99"]

        # How many standard deviations from historical mean
        gap_sigma = (prob_gap - mean_gap) / std_gap if std_gap > 0 else 0.0

        # Classify gap severity
        if prob_gap >= p99:
            gap_percentile = "outlier"
        elif prob_gap >= p95:
            gap_percentile = "extreme"
        elif prob_gap >= mean_gap + std_gap:
            gap_percentile = "elevated"
        else:
            gap_percentile = "normal"

        # Determine divergence type
        band = self._odds_band(odds)
        band_rel = ODDS_BAND_RELIABILITY.get(band, 0.60)

        if gap_percentile in ("outlier", "extreme"):
            # Extreme gap: need to decide value vs error
            if odds >= 4.0 and model_prob > market_prob:
                # Longshot: model says it's more likely than market
                # These are often model over-estimation of underdogs
                divergence_type = "likely_model_error"
            elif odds < 2.0 and model_prob > market_prob:
                # Favorite: model more confident than market
                # These can be genuine value (market over-corrects)
                divergence_type = "likely_value"
            elif model_prob > market_prob and band_rel < 0.65:
                # Model bullish but odds band unreliable
                divergence_type = "likely_model_error"
            else:
                divergence_type = "likely_value"
        elif gap_percentile == "elevated":
            divergence_type = "likely_value" if model_prob > market_prob else "caution"
        else:
            divergence_type = "within_range"

        # Determine flag and action
        if divergence_type == "likely_model_error":
            flag = "red"
            suggested_action = "reject"
            message = (f"Extreme model-market divergence ({prob_gap:.1%}) "
                      f"at odds band {band} (reliability {band_rel:.0%}). "
                      f"Model is likely over-estimating.")
        elif divergence_type == "caution":
            flag = "yellow"
            suggested_action = "caution"
            message = (f"Model is more bearish than market. "
                      f"Verify that the bearish signal isn't model error.")
        elif divergence_type == "likely_value" and gap_percentile in ("extreme", "outlier"):
            flag = "yellow"
            suggested_action = "investigate"
            message = (f"Large model-market gap ({prob_gap:.1%}, {gap_sigma:.1f}σ). "
                      f"Could be genuine value OR model error. "
                      f"At odds band {band} (reliability {band_rel:.0%}), "
                      f"proceed with reduced stake.")
        else:
            flag = "green"
            suggested_action = "proceed"
            message = f"Model-market gap within normal range ({prob_gap:.1%}, {gap_sigma:.1f}σ)."

        details = {
            "gap_sigma": gap_sigma,
            "gap_percentile": gap_percentile,
            "odds_band": band,
            "band_reliability": band_rel,
            "historical_mean": mean_gap,
            "historical_std": std_gap,
        }

        return ConsensusCheck(
            match=match,
            market=market,
            bet_type=bet_type,
            odds=odds,
            model_prob=model_prob,
            market_prob=market_prob,
            prob_gap=prob_gap,
            gap_sigma=gap_sigma,
            gap_percentile=gap_percentile,
            divergence_type=divergence_type,
            odds_band=band,
            band_reliability=band_rel,
            flag=flag,
            message=message,
            suggested_action=suggested_action,
            details=details,
        )

    def batch_check(self, bets: List[Dict]) -> MarketConsensusReport:
        """Run consensus checks on a batch of potential bets."""
        from datetime import datetime

        checks = []
        green = yellow = red = 0

        for bet in bets:
            check = self.check(**bet)
            checks.append(check)
            if check.flag == "red":
                red += 1
            elif check.flag == "yellow":
                yellow += 1
            else:
                green += 1

        return MarketConsensusReport(
            timestamp=datetime.now().isoformat(timespec='minutes'),
            total_checked=len(checks),
            green=green,
            yellow=yellow,
            red=red,
            checks=checks,
        )

    # ------------------------------------------------------------------
    # Calibration feedback
    # ------------------------------------------------------------------

    def update_benchmarks(self, market: str, new_gaps: List[float]):
        """Update historical divergence benchmarks with new data.

        Call this after each settled bet to refine the thresholds.
        """
        if market not in self.divergence_benchmarks:
            self.divergence_benchmarks[market] = {
                "mean": 0.05, "std": 0.04, "p95": 0.12, "p99": 0.17}

        all_gaps = new_gaps  # In production, merge with existing
        if not all_gaps:
            return

        sorted_gaps = sorted(all_gaps)
        n = len(sorted_gaps)
        mean = sum(sorted_gaps) / n
        variance = sum((g - mean) ** 2 for g in sorted_gaps) / n
        std = math.sqrt(variance) if variance > 0 else 0.01
        p95 = sorted_gaps[int(n * 0.95)] if n >= 20 else sorted_gaps[-1]
        p99 = sorted_gaps[int(n * 0.99)] if n >= 100 else sorted_gaps[-1]

        self.divergence_benchmarks[market] = {
            "mean": round(mean, 4),
            "std": round(std, 4),
            "p95": round(p95, 4),
            "p99": round(p99, 4),
        }
