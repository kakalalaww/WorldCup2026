"""
Unified decision scoring for ticket execution.

The detector may find positive EV candidates, but not every positive EV should
be executed with the same confidence.  This layer converts model/market/risk
signals into one structured decision object:

  - decision score
  - grade (A/B/C/D)
  - action (bet / small_bet / watch / reject)
  - market regime (stable / volatile / suspect)
  - stake multiplier
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class DecisionOutcome:
    score: float
    grade: str
    action: str
    market_regime: str
    stake_multiplier: float
    reject_reason: str = ''
    notes: List[str] = field(default_factory=list)
    factors: Dict[str, float] = field(default_factory=dict)


class DecisionEngine:
    """Score whether a model edge deserves execution."""

    def __init__(self, bankroll: Any = None):
        self.bankroll = bankroll

    @staticmethod
    def _clamp(value: float, lo: float, hi: float) -> float:
        return max(lo, min(hi, value))

    def history_clv_bias(self, market: str) -> float:
        if self.bankroll is None:
            return 0.0
        clvs: List[float] = []
        for bet in getattr(self.bankroll, 'history', []):
            if getattr(bet, 'market', '') != market:
                continue
            snap = getattr(bet, 'review_snapshot', {}) or {}
            clv = snap.get('clv')
            if clv is None:
                continue
            try:
                clvs.append(float(clv))
            except (TypeError, ValueError):
                continue
        if not clvs:
            return 0.0
        avg = sum(clvs) / len(clvs)
        return self._clamp(avg, -0.10, 0.10)

    def classify_market_regime(
        self,
        *,
        odds: float,
        prob_gap: float,
        is_single_available: Optional[bool],
        market: str,
        book_snapshot: Optional[Dict[str, Any]] = None,
    ) -> str:
        book_snapshot = book_snapshot or {}
        if prob_gap >= 0.18:
            return 'suspect'
        if odds >= 6.0:
            return 'suspect'
        if is_single_available is False and market in ('1X2', 'RSPF'):
            return 'volatile'

        open_odds = book_snapshot.get('open_odds')
        current_odds = book_snapshot.get('current_odds')
        if open_odds and current_odds:
            try:
                move = abs(float(current_odds) / float(open_odds) - 1.0)
                if move >= 0.18:
                    return 'suspect'
                if move >= 0.10:
                    return 'volatile'
            except (TypeError, ValueError, ZeroDivisionError):
                pass

        if odds >= 4.0 or prob_gap >= 0.12:
            return 'volatile'
        return 'stable'

    def evaluate(
        self,
        *,
        market: str,
        bet_type: str,
        odds: float,
        raw_edge: float,
        calibrated_edge: float,
        reliability: float,
        prob_gap: float,
        edge_significant: bool,
        is_single_available: Optional[bool],
        risk_notes: Optional[List[str]] = None,
        book_snapshot: Optional[Dict[str, Any]] = None,
    ) -> DecisionOutcome:
        risk_notes = list(risk_notes or [])
        regime = self.classify_market_regime(
            odds=odds,
            prob_gap=prob_gap,
            is_single_available=is_single_available,
            market=market,
            book_snapshot=book_snapshot,
        )
        clv_bias = self.history_clv_bias(market)

        edge_component = self._clamp((calibrated_edge - 0.01) / 0.18, -0.30, 1.00)
        raw_edge_component = self._clamp(raw_edge / 0.25, -0.20, 1.00)
        reliability_component = self._clamp(reliability, 0.0, 1.0)
        gap_penalty = self._clamp(prob_gap / 0.25, 0.0, 1.0)
        significance_bonus = 0.07 if edge_significant else -0.02
        single_bonus = 0.03 if is_single_available else (-0.04 if is_single_available is False else 0.0)
        regime_adj = {'stable': 0.06, 'volatile': 0.00, 'suspect': -0.10}[regime]
        clv_adj = 0.40 * clv_bias
        # Removed longshot_adj and note_penalty: these factors are already
        # accounted for in ProbabilityCalibrator (reliability) and
        # _risk_multiplier (stake sizing). Draw adjustment is minimal.

        score = (
            0.28  # base intercept
            + 0.24 * edge_component
            + 0.12 * raw_edge_component
            + 0.22 * reliability_component
            - 0.08 * gap_penalty     # reduced from 0.16 — calibration handles primary gap adj
            + significance_bonus
            + single_bonus
            + regime_adj
            + clv_adj
        )
        score = self._clamp(score, 0.0, 1.0)

        notes: List[str] = []
        if clv_bias > 0.01:
            notes.append(f"historical CLV support {clv_bias:+.1%}")
        elif clv_bias < -0.01:
            notes.append(f"historical CLV drag {clv_bias:+.1%}")
        if regime != 'stable':
            notes.append(f"{regime} regime")
        if is_single_available is False:
            notes.append("not single-pass tradable")
        if prob_gap >= 0.12:
            notes.append(f"wide model-market gap {prob_gap:.1%}")
        notes.extend(risk_notes)

        if score >= 0.72:
            grade, action, mult = 'A', 'bet', 1.00
        elif score >= 0.56:
            grade, action, mult = 'B', 'bet', 0.78
        elif score >= 0.36:
            grade, action, mult = 'C', 'small_bet', 0.48
        else:
            grade, action, mult = 'D', 'reject', 0.0

        mult *= {'stable': 1.00, 'volatile': 0.82, 'suspect': 0.60}[regime]
        if action == 'small_bet':
            mult = min(mult, 0.48)
        reject_reason = ''
        if action == 'reject':
            if calibrated_edge <= 0:
                reject_reason = 'calibrated edge non-positive'
            elif reliability < 0.35:
                reject_reason = 'model reliability too low'
            elif regime == 'suspect':
                reject_reason = 'suspect market regime'
            else:
                reject_reason = 'decision score below execution threshold'

        return DecisionOutcome(
            score=score,
            grade=grade,
            action=action,
            market_regime=regime,
            stake_multiplier=mult,
            reject_reason=reject_reason,
            notes=notes,
            factors={
                'edge_component': edge_component,
                'raw_edge_component': raw_edge_component,
                'reliability_component': reliability_component,
                'gap_penalty': gap_penalty,
                'clv_bias': clv_bias,
            },
        )
