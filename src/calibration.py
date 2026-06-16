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
from datetime import datetime
from typing import Dict, List, Optional

from core import read_json_file, write_json_atomically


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
    """Lightweight market-aware probability calibration (v5: simplified).

    v5 changes:
      - Removed gap_penalty — gap is handled exclusively by DecisionEngine.regime.
      - Removed odds_band reliability adjustments — those are handled by
        _risk_multiplier (stake sizing) and _risk_adjusted_confidence (tier capping).
      - Calibration now does ONE thing: reliability-weighted blend of model and market.
      - Structural penalties (non-single, parlay variance, RSPF complexity) remain
        because they reflect genuine differences in market efficiency, not edge noise.
    """

    BASE_RELIABILITY = {
        '1X2': 0.82,          # v5: lowered — model has 8 data points, not 200
        'RSPF': 0.74,
        'over_under': 0.76,
        'btts': 0.74,
        'parlay': 0.55,
    }

    MIN_RELIABILITY = 0.25
    MAX_RELIABILITY = 0.92
    REGISTRY_PATH = "data/model_registry/calibration.json"

    def __init__(self, registry_path: str = REGISTRY_PATH):
        self.registry_path = registry_path
        self.registry = self._load_registry()

    def _load_registry(self) -> Dict:
        payload = read_json_file(self.registry_path, default=None)
        if not isinstance(payload, dict):
            return self._default_registry()
        markets = payload.get("markets", {})
        if not isinstance(markets, dict):
            return self._default_registry()
        return payload

    def _default_registry(self) -> Dict:
        return {
            "schema_version": "v1",
            "updated_at": datetime.now().isoformat(timespec="seconds"),
            "generated_by": "ProbabilityCalibrator",
            "markets": {
                market: {
                    "reliability": value,
                    "sample_count": 0,
                    "source_window": "bootstrap",
                    "notes": "code default",
                }
                for market, value in self.BASE_RELIABILITY.items()
            },
        }

    def save_registry(self) -> None:
        write_json_atomically(self.registry_path, self.registry, backup=True)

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
        """v5: Reliability-weighted blend of model and market probability.

        Only structural market-efficiency penalties apply here.
        Edge/noise concerns (gap, odds bands, weak CI) are handled by:
          - DecisionEngine.classify_market_regime (gap → regime)
          - _risk_multiplier (odds → stake haircut)
          - _risk_adjusted_confidence (CI → confidence cap)
        """
        market_key = market if market in self.BASE_RELIABILITY else '1X2'
        band = self.odds_band(odds)
        registry_entry = (self.registry.get("markets", {}) or {}).get(market_key, {})
        reliability = float(registry_entry.get("reliability", self.BASE_RELIABILITY.get(market_key, 0.68)))

        notes: List[str] = []

        # Structural penalties only — market efficiency, not edge noise
        if is_single_available is False:
            reliability -= 0.05
            notes.append("non-single market penalty")
        if market_key == 'RSPF':
            reliability -= 0.03
            notes.append("handicap market complexity")
        if market_key == 'parlay':
            reliability -= 0.08
            notes.append("parlay compounding variance")
        if bet_type in ('draw', 'rspf_draw'):
            reliability -= 0.02
            notes.append("draw calibration discount")
        if not edge_significant:
            reliability -= 0.02
            notes.append("weak CI discount")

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
