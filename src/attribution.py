"""
Post-Match Attribution & Calibration Feedback Loop v1
======================================================
Closes the quant loop: bet → result → record → analyze → recalibrate.

Features:
  - Calibration Curve: predicted probability buckets vs actual hit rate
  - Brier Score decomposition (Reliability + Resolution + Uncertainty)
  - Log-Loss tracking per market
  - Auto-trigger: after N new settlements, recalibrate model params
  - Per-market & per-odds-band breakdown

This addresses the #5 audit finding — the infrastructure exists (Bet v4 fields,
Brier grid search in calibrate.py) but wasn't automated for live feedback.
"""

from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, List, Optional, Tuple


# ---------------------------------------------------------------------------
# Data Classes
# ---------------------------------------------------------------------------

@dataclass
class CalibrationBucket:
    """One probability bucket in the calibration curve."""
    bin_range: str           # "0.00-0.10", "0.10-0.20", ...
    bin_low: float
    bin_high: float
    count: int = 0
    predicted_avg: float = 0.0   # Average predicted probability in this bin
    actual_rate: float = 0.0     # Actual win rate in this bin
    wins: int = 0

    @property
    def calibration_error(self) -> float:
        """Positive = over-estimated, negative = under-estimated."""
        if self.count == 0:
            return 0.0
        return self.predicted_avg - self.actual_rate

    @property
    def reliability_component(self) -> float:
        """Contribution to Brier reliability term."""
        if self.count == 0:
            return 0.0
        return self.count * (self.predicted_avg - self.actual_rate) ** 2


@dataclass
class AttributionReport:
    """Complete post-match attribution analysis."""
    generated_at: str
    total_bets: int
    settled_bets: int
    pending_bets: int

    # Overall metrics
    brier_score: float
    brier_reliability: float      # How well calibrated
    brier_resolution: float       # How well it separates winners from losers
    brier_uncertainty: float      # Inherent uncertainty
    log_loss: float
    roi: float
    win_rate: float
    avg_edge: float
    avg_clv: float                # Average closing line value

    # Calibration curve
    calibration_curve: List[CalibrationBucket] = field(default_factory=list)

    # Per-market breakdown
    by_market: Dict[str, Dict] = field(default_factory=dict)

    # Per-odds-band breakdown
    by_odds_band: Dict[str, Dict] = field(default_factory=dict)

    # Flags
    is_overconfident: bool = False   # Model consistently over-estimates
    is_underconfident: bool = False  # Model consistently under-estimates
    needs_recalibration: bool = False

    @property
    def summary(self) -> str:
        lines = [
            "=" * 70,
            f" POST-MATCH ATTRIBUTION REPORT — {self.generated_at}",
            f" {self.settled_bets} settled / {self.pending_bets} pending "
            f"(of {self.total_bets} total)",
            "=" * 70,
            "",
            " 📊 OVERALL METRICS",
            f"   Brier Score:      {self.brier_score:.4f} (0=perfect, 0.25=naive)",
            f"   Log Loss:         {self.log_loss:.4f}",
            f"   ROI:              {self.roi:+.1%}",
            f"   Win Rate:         {self.win_rate:.1%}",
            f"   Avg Edge:         {self.avg_edge:+.1%}",
            f"   Avg CLV:          {self.avg_clv:+.1%}",
            "",
            " 📈 CALIBRATION CURVE",
        ]

        if self.calibration_curve:
            lines.append(f"   {'Bin':<12} {'N':>4} {'PredAvg':>8} {'Actual':>8} "
                        f"{'Error':>8} {'Status'}")
            lines.append("   " + "-" * 52)
            for b in self.calibration_curve:
                if b.count > 0:
                    err = b.calibration_error
                    status = ("⚠️ OVER" if err > 0.05 else
                             "➡️ UNDER" if err < -0.05 else "✅ CALIB")
                    lines.append(f"   {b.bin_range:<12} {b.count:>4} "
                               f"{b.predicted_avg:>8.1%} {b.actual_rate:>8.1%} "
                               f"{err:>+8.1%} {status}")

        # Alerts
        lines.append("")
        if self.is_overconfident:
            lines.append("   ⚠️  MODEL IS OVERCONFIDENT — predicted > actual across buckets")
        if self.is_underconfident:
            lines.append("   ⚠️  MODEL IS UNDERCONFIDENT — actual > predicted across buckets")
        if self.needs_recalibration:
            lines.append("   🔄 RECALIBRATION RECOMMENDED — Brier reliability > threshold")

        if self.by_market:
            lines.append("\n 📊 BY MARKET")
            for market, stats in sorted(self.by_market.items()):
                lines.append(f"   {market:<15} N={stats['count']:>3} "
                           f"Brier={stats['brier']:.4f} "
                           f"ROI={stats['roi']:>+.1%} "
                           f"WR={stats['win_rate']:.1%}")

        return "\n".join(lines)


# ---------------------------------------------------------------------------
# Attribution Engine
# ---------------------------------------------------------------------------

class AttributionEngine:
    """Tracks bet outcomes and computes calibration metrics."""

    NUM_BINS = 10                # 10 probability buckets (0-0.1, 0.1-0.2, ...)
    RECAL_THRESHOLD = 0.06       # Brier reliability > 0.06 → recalibrate
    MIN_BETS_FOR_ANALYSIS = 5    # Minimum settled bets for meaningful stats

    def __init__(self, attribution_path: str = "data/attribution.json"):
        self.attribution_path = attribution_path
        self.settled_outcomes: List[Dict] = []
        self._load()

    def _load(self):
        if not os.path.exists(self.attribution_path):
            self.settled_outcomes = []
            return
        try:
            with open(self.attribution_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            self.settled_outcomes = data.get("outcomes", [])
        except (json.JSONDecodeError, OSError):
            self.settled_outcomes = []

    def _save(self):
        os.makedirs(os.path.dirname(self.attribution_path), exist_ok=True)
        data = {
            "updated_at": datetime.now().isoformat(),
            "total_outcomes": len(self.settled_outcomes),
            "outcomes": self.settled_outcomes,
        }
        with open(self.attribution_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)

    # ------------------------------------------------------------------
    # Recording
    # ------------------------------------------------------------------

    def record_settlement(self, *, match: str, market: str, bet_type: str,
                          odds: float, model_prob: float, market_prob: float,
                          stake: float, profit: float, result: str,
                          settled_at: str, clv: Optional[float] = None):
        """Record a settled bet for attribution tracking.

        Call this every time a bet is settled (win or loss).
        """
        outcome = {
            "match": match,
            "market": market,
            "bet_type": bet_type,
            "odds": odds,
            "model_prob": model_prob,
            "market_prob": market_prob,
            "stake": stake,
            "profit": profit,
            "result": result,
            "settled_at": settled_at,
            "clv": clv,
        }
        self.settled_outcomes.append(outcome)
        self._save()

    def record_from_bankroll(self, bankroll_history: List):
        """Sync attribution database from bankroll history.

        Extracts all settled bets with necessary fields.
        """
        for bet in bankroll_history:
            if bet.result is None:
                continue  # Skip pending

            # Check if already recorded
            match = getattr(bet, 'match', '')
            settled = getattr(bet, 'settled_at', '') or ''
            already_exists = any(
                o.get('match') == match and o.get('settled_at') == settled
                for o in self.settled_outcomes
            )
            if already_exists:
                continue

            self.record_settlement(
                match=match,
                market=getattr(bet, 'market', '1X2'),
                bet_type=getattr(bet, 'bet_type', ''),
                odds=getattr(bet, 'odds', 0),
                model_prob=getattr(bet, 'model_prob', 0),
                market_prob=self._extract_market_prob(bet),
                stake=getattr(bet, 'stake', 0),
                profit=getattr(bet, 'profit', 0) or 0,
                result=getattr(bet, 'result', 'loss'),
                settled_at=settled,
                clv=self._extract_clv(bet),
            )

    @staticmethod
    def _extract_market_prob(bet) -> float:
        """Extract market implied probability from bet's review snapshot."""
        review = getattr(bet, 'review_snapshot', {}) or {}
        return review.get('market_prob', 0.0)

    @staticmethod
    def _extract_clv(bet) -> Optional[float]:
        """Extract CLV from bet's review snapshot."""
        review = getattr(bet, 'review_snapshot', {}) or {}
        return review.get('clv')

    # ------------------------------------------------------------------
    # Analysis
    # ------------------------------------------------------------------

    def analyze(self) -> AttributionReport:
        """Generate full attribution report from settled outcomes."""
        outcomes = self.settled_outcomes
        total = len(outcomes)
        wins = [o for o in outcomes if o["result"] == "win"]
        losses = [o for o in outcomes if o["result"] == "loss"]
        win_count = len(wins)
        loss_count = len(losses)

        # Basic stats
        total_staked = sum(o["stake"] for o in outcomes)
        total_profit = sum(o["profit"] for o in outcomes)
        roi = total_profit / total_staked if total_staked > 0 else 0.0
        win_rate = win_count / total if total > 0 else 0.0
        avg_edge = sum(o.get("model_prob", 0) * o["odds"] - 1
                      for o in outcomes) / total if total > 0 else 0.0
        avg_clv = sum(o.get("clv", 0) or 0 for o in outcomes) / total if total > 0 else 0.0

        # Brier Score decomposition (3-component)
        brier, reliability, resolution, uncertainty = self._compute_brier(outcomes)

        # Log Loss
        log_loss = self._compute_log_loss(outcomes)

        # Calibration curve
        curve = self._build_calibration_curve(outcomes)

        # By market
        by_market = self._compute_by_market(outcomes)

        # By odds band
        by_odds_band = self._compute_by_odds_band(outcomes)

        # Flags
        overconfident = False
        underconfident = False
        positive_errors = sum(1 for b in curve if b.calibration_error > 0.03 and b.count >= 2)
        negative_errors = sum(1 for b in curve if b.calibration_error < -0.03 and b.count >= 2)
        if positive_errors >= 2:
            overconfident = True
        if negative_errors >= 2:
            underconfident = True

        needs_recal = (reliability > self.RECAL_THRESHOLD and
                      total >= self.MIN_BETS_FOR_ANALYSIS)

        return AttributionReport(
            generated_at=datetime.now().isoformat(timespec='minutes'),
            total_bets=total,
            settled_bets=total,
            pending_bets=0,
            brier_score=brier,
            brier_reliability=reliability,
            brier_resolution=resolution,
            brier_uncertainty=uncertainty,
            log_loss=log_loss,
            roi=roi,
            win_rate=win_rate,
            avg_edge=avg_edge,
            avg_clv=avg_clv,
            calibration_curve=curve,
            by_market=by_market,
            by_odds_band=by_odds_band,
            is_overconfident=overconfident,
            is_underconfident=underconfident,
            needs_recalibration=needs_recal,
        )

    # ------------------------------------------------------------------
    # Core Metrics
    # ------------------------------------------------------------------

    def _compute_brier(self, outcomes: List[Dict]) -> Tuple[float, float, float, float]:
        """Compute Brier Score and its 3-component decomposition.

        Brier = Reliability - Resolution + Uncertainty
        (Murphy 1973 decomposition)

        Returns: (brier, reliability, resolution, uncertainty)
        """
        n = len(outcomes)
        if n < 2:
            return 0.0, 0.0, 0.0, 0.0

        # Per-outcome Brier
        brier_sum = 0.0
        for o in outcomes:
            prob = o.get("model_prob", 0)
            actual = 1.0 if o["result"] == "win" else 0.0
            brier_sum += (prob - actual) ** 2
        brier = brier_sum / n

        # 3-component decomposition
        # Bin outcomes by predicted probability
        bins = self._bin_outcomes(outcomes)
        reliability = 0.0
        resolution = 0.0

        base_rate = sum(1 for o in outcomes if o["result"] == "win") / n
        uncertainty = base_rate * (1 - base_rate)

        for _bin_low, _bin_high, bin_outcomes in bins:
            if not bin_outcomes:
                continue
            k = len(bin_outcomes)
            pred_avg = sum(o.get("model_prob", 0) for o in bin_outcomes) / k
            actual_avg = sum(1 for o in bin_outcomes if o["result"] == "win") / k
            reliability += k * (pred_avg - actual_avg) ** 2
            resolution += k * (actual_avg - base_rate) ** 2

        reliability /= n
        resolution /= n

        return brier, reliability, resolution, uncertainty

    def _compute_log_loss(self, outcomes: List[Dict]) -> float:
        """Compute Log Loss (cross-entropy)."""
        n = len(outcomes)
        if n == 0:
            return 0.0
        total = 0.0
        for o in outcomes:
            prob = max(0.001, min(0.999, o.get("model_prob", 0.5)))
            actual = 1.0 if o["result"] == "win" else 0.0
            total -= actual * math.log(prob) + (1 - actual) * math.log(1 - prob)
        return total / n

    def _bin_outcomes(self, outcomes: List[Dict]) -> List[Tuple[float, float, List[Dict]]]:
        """Group outcomes into probability bins."""
        bin_width = 1.0 / self.NUM_BINS
        bins = []
        for i in range(self.NUM_BINS):
            low = i * bin_width
            high = (i + 1) * bin_width
            bin_outcomes = [
                o for o in outcomes
                if low <= o.get("model_prob", 0) < high
            ]
            bins.append((low, high, bin_outcomes))
        return bins

    def _build_calibration_curve(self, outcomes: List[Dict]) -> List[CalibrationBucket]:
        """Build calibration curve from outcomes."""
        bins = self._bin_outcomes(outcomes)
        curve = []
        for low, high, bin_outcomes in bins:
            k = len(bin_outcomes)
            wins = sum(1 for o in bin_outcomes if o["result"] == "win")
            pred_avg = (sum(o.get("model_prob", 0) for o in bin_outcomes) / k
                       if k > 0 else 0.0)
            actual_rate = wins / k if k > 0 else 0.0

            curve.append(CalibrationBucket(
                bin_range=f"{low:.2f}-{high:.2f}",
                bin_low=low,
                bin_high=high,
                count=k,
                predicted_avg=pred_avg,
                actual_rate=actual_rate,
                wins=wins,
            ))
        return curve

    def _compute_by_market(self, outcomes: List[Dict]) -> Dict[str, Dict]:
        """Compute per-market statistics."""
        by_market: Dict[str, List[Dict]] = {}
        for o in outcomes:
            market = o.get("market", "1X2")
            by_market.setdefault(market, []).append(o)

        result = {}
        for market, outs in by_market.items():
            n = len(outs)
            wins = sum(1 for o in outs if o["result"] == "win")
            stakes = sum(o["stake"] for o in outs)
            profits = sum(o["profit"] for o in outs)
            brier_sum = sum((o.get("model_prob", 0) - (1.0 if o["result"] == "win" else 0.0)) ** 2
                          for o in outs)

            result[market] = {
                "count": n,
                "win_rate": wins / n if n > 0 else 0.0,
                "roi": profits / stakes if stakes > 0 else 0.0,
                "brier": brier_sum / n if n > 0 else 0.0,
            }
        return result

    def _compute_by_odds_band(self, outcomes: List[Dict]) -> Dict[str, Dict]:
        """Compute per-odds-band statistics."""
        bands = {
            "lt2": [],
            "2_3": [],
            "3_4": [],
            "4_6": [],
            "6p": [],
        }
        for o in outcomes:
            odds = o.get("odds", 0)
            if odds < 2.0:
                bands["lt2"].append(o)
            elif odds < 3.0:
                bands["2_3"].append(o)
            elif odds < 4.0:
                bands["3_4"].append(o)
            elif odds < 6.0:
                bands["4_6"].append(o)
            else:
                bands["6p"].append(o)

        result = {}
        for band, outs in bands.items():
            if not outs:
                continue
            n = len(outs)
            wins = sum(1 for o in outs if o["result"] == "win")
            stakes = sum(o["stake"] for o in outs)
            profits = sum(o["profit"] for o in outs)
            brier = sum((o.get("model_prob", 0) - (1.0 if o["result"] == "win" else 0.0)) ** 2
                       for o in outs) / n

            result[band] = {
                "count": n,
                "win_rate": wins / n,
                "roi": profits / stakes if stakes > 0 else 0.0,
                "brier": brier,
                "pred_vs_actual": wins / n if n > 0 else 0.0,
            }
        return result

    # ------------------------------------------------------------------
    # Auto-recalibration trigger
    # ------------------------------------------------------------------

    def should_recalibrate(self) -> Tuple[bool, str]:
        """Check if model parameters need recalibration.

        Returns (should_recalibrate, reason).
        """
        if len(self.settled_outcomes) < self.MIN_BETS_FOR_ANALYSIS:
            return False, (f"Need {self.MIN_BETS_FOR_ANALYSIS} settled bets, "
                           f"have {len(self.settled_outcomes)}")

        report = self.analyze()

        if report.needs_recalibration:
            return True, (f"Brier reliability {report.brier_reliability:.4f} "
                          f"exceeds threshold {self.RECAL_THRESHOLD:.4f}")

        if report.is_overconfident:
            return True, "Model is overconfident across multiple probability buckets"

        return False, "Model calibration within acceptable range"
