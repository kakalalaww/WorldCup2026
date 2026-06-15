"""
Probability calibration layer for betting decisions.

This module sits between raw model output and final stake sizing.  It does not
replace the core Poisson model; it tempers model confidence where the current
system is known to be fragile:

  - high-odds longshots
  - large model-vs-market probability gaps
  - weak-confidence / non-single markets
  - structurally noisier markets such as parlays
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional


@dataclass
class CalibrationAdjustment:
    raw_prob: float
    market_prob: float
    calibrated_prob: float
    reliability: float
    model_weight: float
    market_weight: float
    odds_band: str
    notes: List[str] = field(default_factory=list)


class ProbabilityCalibrator:
    """Lightweight market-aware probability calibration."""

    BASE_RELIABILITY = {
        '1X2': 0.85,       # further raised (empirical: raw model Brier 0.165 is very good)
        'RSPF': 0.78,      # raised
        'over_under': 0.80, # raised
        'btts': 0.78,      # raised
        'parlay': 0.60,    # raised
    }

    ODDS_RELIABILITY_ADJ = {
        'lt2': +0.04,      # minimal adjustments — raw model is well-calibrated
        '2_3': +0.01,
        '3_4': -0.01,
        '4_6': -0.02,
        '6_10': -0.04,
        '10p': -0.06,
    }

    MIN_RELIABILITY = 0.25
    MAX_RELIABILITY = 0.92
    LARGE_GAP_THRESHOLD = 0.12
    EXTREME_GAP_THRESHOLD = 0.18
    GAP_MAX_PENALTY = 0.04          # Reduced from 0.08 — gap also affects regime + score
    GAP_PENALTY_FACTOR = 0.15       # Reduced from 0.30 — milder discount per % gap

    def odds_band(self, odds: float) -> str:
        if odds < 2.0:
            return 'lt2'
        if odds < 3.0:
            return '2_3'
        if odds < 4.0:
            return '3_4'
        if odds < 6.0:
            return '4_6'
        if odds < 10.0:
            return '6_10'
        return '10p'

    @staticmethod
    def _clamp_prob(value: float) -> float:
        return min(0.97, max(0.03, value))

    def calibrate(
        self,
        *,
        market: str,
        model_prob: float,
        market_prob: float,
        odds: float,
        bet_type: str = '',
        edge_significant: bool = True,
        is_single_available: Optional[bool] = None,
    ) -> CalibrationAdjustment:
        market_key = market if market in self.BASE_RELIABILITY else '1X2'
        band = self.odds_band(odds)
        reliability = self.BASE_RELIABILITY.get(market_key, 0.68)
        reliability += self.ODDS_RELIABILITY_ADJ.get(band, 0.0)

        notes: List[str] = []
        prob_gap = abs(model_prob - market_prob)

        if odds >= 4.0:
            notes.append("longshot calibration haircut")
        if prob_gap >= self.LARGE_GAP_THRESHOLD:
            reliability -= min(self.GAP_MAX_PENALTY, prob_gap * self.GAP_PENALTY_FACTOR)
            notes.append(f"model-market gap penalty ({prob_gap:.1%})")
        if prob_gap >= self.EXTREME_GAP_THRESHOLD:
            reliability -= 0.04
            notes.append("extreme divergence extra penalty")
        if not edge_significant:
            reliability -= 0.03
            notes.append("weak edge confidence interval penalty")
        if is_single_available is False:
            reliability -= 0.05
            notes.append("non-single market penalty")
        if market_key == 'RSPF':
            reliability -= 0.03
            notes.append("handicap market complexity penalty")
        if market_key == 'parlay':
            reliability -= 0.08
            notes.append("parlay compounding variance penalty")
        if bet_type in ('draw', 'rspf_draw'):
            reliability -= 0.02
            notes.append("draw calibration penalty")

        reliability = max(self.MIN_RELIABILITY, min(self.MAX_RELIABILITY, reliability))
        model_weight = reliability
        market_weight = 1.0 - model_weight
        calibrated = model_weight * model_prob + market_weight * market_prob
        calibrated = self._clamp_prob(calibrated)

        return CalibrationAdjustment(
            raw_prob=model_prob,
            market_prob=market_prob,
            calibrated_prob=calibrated,
            reliability=reliability,
            model_weight=model_weight,
            market_weight=market_weight,
            odds_band=band,
            notes=notes,
        )
