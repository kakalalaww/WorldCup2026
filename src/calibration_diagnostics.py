"""
Calibration Diagnostics & Backtest Validator
=============================================
Phase 2 compliance: probability calibration curve + settled-bets backtest.

Reads bankroll.json, extracts settled bets with model probabilities,
and produces:
  1. Reliability curve (binned predicted vs actual frequency)
  2. Edge calibration check (model edge vs realized return)
  3. By-market and by-confidence breakdown

Usage:
  python src/calibration_diagnostics.py              # Full report
  python src/calibration_diagnostics.py --brief       # Summary only
"""

from __future__ import annotations

import json
import os
import sys
import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import numpy as np
from scipy import stats as sp_stats

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))


# ---------------------------------------------------------------------------
# Data extraction
# ---------------------------------------------------------------------------

@dataclass
class CalibrationPoint:
    """One settled bet usable for calibration."""
    bet_id: str
    date: str
    match: str
    bet_type: str
    market: str
    odds: float
    stake: float
    model_prob_raw: float
    model_prob_calibrated: float
    edge_raw: float
    edge_calibrated: float
    confidence: str
    decision_grade: str
    won: bool
    profit: float


def recompute_calibrated_prob(
    raw_prob: float, market_prob: float, odds: float,
    market: str, bet_type: str = "", is_single: bool = True,
) -> float:
    """Recompute what the CURRENT calibration layer would produce."""
    from calibration import ProbabilityCalibrator
    cal = ProbabilityCalibrator()
    # Build a minimal edge_ci to avoid None issues
    edge = raw_prob * odds - 1.0
    se = odds * math.sqrt(raw_prob * (1 - raw_prob) / 128)
    snr = abs(edge) / se if se > 0 else 0
    significant = snr >= 1.2 and (edge - 1.28 * se) > 0
    result = cal.calibrate(
        market=market,
        model_prob=raw_prob,
        market_prob=market_prob,
        odds=odds,
        bet_type=bet_type,
        edge_significant=significant,
        is_single_available=is_single,
    )
    return result.calibrated_prob, result.reliability


def extract_calibration_points(
    bankroll_path: str = "data/bankroll.json",
    recompute: bool = True,
) -> List[CalibrationPoint]:
    """Pull settled, non-injection 1X2 bets from bankroll history."""
    with open(bankroll_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    points: List[CalibrationPoint] = []
    for b in data.get("history", []):
        # Skip non-results and injections
        result = b.get("result")
        if result is None or result == "injection":
            continue

        # Extract probabilities from decision_snapshot if available
        ds = b.get("decision_snapshot", {}) or {}
        raw_p = float(ds.get("raw_prob", b.get("model_prob", 0)))
        old_cal_p = float(ds.get("calibrated_prob", raw_p))
        raw_edge = float(ds.get("raw_edge", b.get("edge", 0)))
        grade = str(ds.get("grade", "--"))
        market = str(b.get("market", "1X2"))
        bet_type = str(b.get("bet_type", ""))
        odds = float(b.get("odds", 1))
        market_imp = float(ds.get("market_prob", 1.0 / odds if odds > 0 else 0))
        is_single = bool(ds.get("single_available", True))
        old_cal_edge = float(ds.get("calibrated_edge", raw_edge))

        # Recompute with CURRENT calibration parameters
        if recompute:
            new_cal_p, new_rel = recompute_calibrated_prob(
                raw_p, market_imp, odds, market, bet_type, is_single,
            )
            new_cal_edge = new_cal_p * odds - 1.0
        else:
            new_cal_p = old_cal_p
            new_cal_edge = old_cal_edge
            new_rel = float(ds.get("calibration_reliability", 0.0))

        won = result == "win"

        points.append(CalibrationPoint(
            bet_id=str(b.get("bet_id", "")),
            date=str(b.get("date", "")),
            match=str(b.get("match", "")),
            bet_type=bet_type,
            market=market,
            odds=odds,
            stake=float(b.get("stake", 0)),
            model_prob_raw=raw_p,
            model_prob_calibrated=new_cal_p,
            edge_raw=raw_edge,
            edge_calibrated=new_cal_edge,
            confidence=str(b.get("confidence", "low")),
            decision_grade=grade,
            won=won,
            profit=float(b.get("profit", 0)),
        ))

    return points


# ---------------------------------------------------------------------------
# Reliability curve (binned calibration)
# ---------------------------------------------------------------------------

@dataclass
class ReliabilityBin:
    bin_label: str
    n_bets: int
    mean_predicted: float
    mean_actual: float
    calibration_error: float  # predicted - actual
    edge_mean: float
    realized_return: float


def compute_reliability_curve(
    points: List[CalibrationPoint],
    prob_key: str = "model_prob_calibrated",
    n_bins: int = 4,
) -> List[ReliabilityBin]:
    """Bin predictions and compare to actual win frequency."""
    if len(points) < 2:
        return []

    probs = np.array([getattr(p, prob_key) for p in points])
    actuals = np.array([1.0 if p.won else 0.0 for p in points])
    edges = np.array([p.edge_calibrated for p in points])
    returns = np.array([p.profit / max(p.stake, 1) for p in points])

    # Use quantile-based bins so each bin has roughly equal membership
    try:
        bin_edges = np.quantile(probs, np.linspace(0, 1, n_bins + 1))
        # Ensure unique edges
        bin_edges = np.unique(bin_edges)
        if len(bin_edges) < 2:
            return []
        bin_indices = np.digitize(probs, bin_edges[:-1], right=True)
    except Exception:
        return []

    bins: List[ReliabilityBin] = []
    for i in range(1, len(bin_edges)):
        mask = (bin_indices == i) | ((i == len(bin_edges) - 1) & (bin_indices >= i))
        mask = mask & (np.isfinite(probs))
        if mask.sum() == 0:
            continue
        lo, hi = bin_edges[i - 1], bin_edges[i]
        bins.append(ReliabilityBin(
            bin_label=f"{lo:.1%}–{hi:.1%}",
            n_bets=int(mask.sum()),
            mean_predicted=float(probs[mask].mean()),
            mean_actual=float(actuals[mask].mean()),
            calibration_error=float(probs[mask].mean() - actuals[mask].mean()),
            edge_mean=float(edges[mask].mean()),
            realized_return=float(returns[mask].mean()),
        ))

    return bins


# ---------------------------------------------------------------------------
# Statistical tests
# ---------------------------------------------------------------------------

def brier_score(points: List[CalibrationPoint], prob_key: str = "model_prob_calibrated") -> float:
    """Brier score: mean((p - outcome)^2). Lower = better calibration."""
    if not points:
        return float("nan")
    probs = np.array([getattr(p, prob_key) for p in points])
    outcomes = np.array([1.0 if p.won else 0.0 for p in points])
    return float(np.mean((probs - outcomes) ** 2))


def log_loss(points: List[CalibrationPoint], prob_key: str = "model_prob_calibrated") -> float:
    """Log loss / cross-entropy. Penalizes overconfidence more than Brier."""
    if not points:
        return float("nan")
    probs = np.clip([getattr(p, prob_key) for p in points], 1e-12, 1 - 1e-12)
    outcomes = np.array([1.0 if p.won else 0.0 for p in points])
    return float(-np.mean(outcomes * np.log(probs) + (1 - outcomes) * np.log(1 - probs)))


def edge_realized_correlation(points: List[CalibrationPoint]) -> float:
    """Correlation between calibrated edge and realized return. Should be >0."""
    if len(points) < 3:
        return float("nan")
    edges = np.array([p.edge_calibrated for p in points])
    returns = np.array([p.profit / max(p.stake, 1) for p in points])
    mask = np.isfinite(edges) & np.isfinite(returns)
    if mask.sum() < 3:
        return float("nan")
    r, _ = sp_stats.pearsonr(edges[mask], returns[mask])
    return float(r)


# ---------------------------------------------------------------------------
# Report formatting
# ---------------------------------------------------------------------------

def format_diagnostics_report(
    points: List[CalibrationPoint],
    brief: bool = False,
) -> str:
    """Produce the full calibration diagnostics report."""
    if not points:
        return "No settled calibration points available. Settle some bets first."

    n_total = len(points)
    n_won = sum(1 for p in points if p.won)
    n_1x2 = sum(1 for p in points if p.market == "1X2")

    lines = [
        "=" * 70,
        "  CALIBRATION DIAGNOSTICS REPORT",
        f"  {n_total} settled bets ({n_won} wins, {n_won/n_total:.0%} WR) | "
        f"{n_1x2} 1X2 | {n_total - n_1x2} other markets",
        "=" * 70,
    ]

    # --- Score cards ---
    brier_raw = brier_score(points, "model_prob_raw")
    brier_cal = brier_score(points, "model_prob_calibrated")
    ll_raw = log_loss(points, "model_prob_raw")
    ll_cal = log_loss(points, "model_prob_calibrated")
    edge_corr = edge_realized_correlation(points)

    lines.append(f"\n  Scoring (lower Brier/LogLoss = better calibration):")
    lines.append(f"  {'':<25} {'Brier':>8} {'LogLoss':>8}")
    lines.append(f"  {'Raw model prob':<25} {brier_raw:>8.4f} {ll_raw:>8.4f}")
    lines.append(f"  {'Calibrated prob':<25} {brier_cal:>8.4f} {ll_cal:>8.4f}")
    lines.append(f"  {'':<25} {'':>8} {'':>8}")
    lines.append(f"  Edge↔Return correlation: {edge_corr:+.3f} "
                 f"{'(good)' if edge_corr > 0.2 else '(weak/negative — recalibrate)' if edge_corr < 0 else '(marginal)'}")

    # --- Reliability curve ---
    lines.append(f"\n  Reliability Curve (calibrated probability → actual win%):")
    bins = compute_reliability_curve(points)
    if bins:
        lines.append(f"  {'Bin':<14} {'N':>4} {'Predicted':>10} {'Actual':>10} {'Error':>10} {'Edge':>10} {'Realized':>10}")
        lines.append(f"  {'─'*70}")
        for b in bins:
            lines.append(
                f"  {b.bin_label:<14} {b.n_bets:>4} {b.mean_predicted:>10.1%} "
                f"{b.mean_actual:>10.1%} {b.calibration_error:>+10.1%} "
                f"{b.edge_mean:>+10.1%} {b.realized_return:>+10.1%}"
            )
    else:
        lines.append("  Insufficient data for reliability bins (need ≥2 points).")

    # --- By confidence tier ---
    lines.append(f"\n  By Confidence Tier:")
    for conf in ("high", "medium", "low"):
        subset = [p for p in points if p.confidence == conf]
        if not subset:
            continue
        w = sum(1 for p in subset if p.won)
        total_edge = sum(p.edge_calibrated for p in subset)
        total_return = sum(p.profit for p in subset) / max(sum(p.stake for p in subset), 1)
        lines.append(
            f"  {conf.upper():<7} {len(subset):>3} bets | {w}/{len(subset)} wins ({w/len(subset):.0%}) | "
            f"Avg cal edge: {total_edge/len(subset):+.1%} | ROI: {total_return:+.1%}"
        )

    # --- By market ---
    lines.append(f"\n  By Market:")
    markets = sorted(set(p.market for p in points))
    for mkt in markets:
        subset = [p for p in points if p.market == mkt]
        w = sum(1 for p in subset if p.won)
        lines.append(
            f"  {mkt:<10} {len(subset):>3} bets | {w}/{len(subset)} wins | "
            f"P&L: ¥{sum(p.profit for p in subset):+.0f}"
        )

    # --- Per-bet detail ---
    if not brief:
        lines.append(f"\n  Per-Bet Detail:")
        lines.append(f"  {'Date':<12} {'Match':<28} {'Type':<12} {'Odds':>6} {'Raw P':>7} {'Cal P':>7} {'Outcome':>8} {'P&L':>8}")
        lines.append(f"  {'─'*95}")
        for p in sorted(points, key=lambda x: x.date):
            lines.append(
                f"  {p.date:<12} {p.match[:26]:<28} {p.bet_type[:10]:<12} "
                f"{p.odds:>6.2f} {p.model_prob_raw:>7.1%} {p.model_prob_calibrated:>7.1%} "
                f"{'✅' if p.won else '❌':>8} ¥{p.profit:>+7.0f}"
            )

    # --- Recommendations ---
    lines.append(f"\n  {'─'*70}")
    lines.append("  RECOMMENDATIONS:")
    if brier_cal < brier_raw:
        lines.append(f"  ✅ Calibration layer improves Brier score "
                     f"({brier_raw:.4f}→{brier_cal:.4f})")
    else:
        lines.append(f"  ⚠️  Calibration DEGRADES Brier score "
                     f"({brier_raw:.4f}→{brier_cal:.4f}) — retune")
    if edge_corr > 0.15:
        lines.append(f"  ✅ Model edge positively correlates with returns (r={edge_corr:.3f})")
    else:
        lines.append(f"  ⚠️  Model edge has weak/negative return correlation (r={edge_corr:.3f})")
    if n_total < 20:
        lines.append(f"  ⚠️  Only {n_total} data points — need ≥20 for reliable diagnostics")
    if n_1x2 < 5:
        lines.append(f"  ⚠️  Only {n_1x2} 1X2 bets — parlay/CS bets dilute signal")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main():
    import argparse
    parser = argparse.ArgumentParser(description="Calibration Diagnostics")
    parser.add_argument("--brief", action="store_true", help="Summary only")
    parser.add_argument("--bankroll", type=str, default="data/bankroll.json")
    args = parser.parse_args()

    points = extract_calibration_points(args.bankroll)
    print(format_diagnostics_report(points, brief=args.brief))


if __name__ == "__main__":
    main()
