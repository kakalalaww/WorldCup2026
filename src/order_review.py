"""
Pending order re-evaluation against live odds and current model.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from analyzer import ValueDetector, remove_vig_shin
from bankroll import Bankroll, Bet
from live_api import LiveMatch, find_live_match
from predictor import PoissonPredictor


@dataclass
class OrderReview:
    bet: Bet
    status: str
    current_odds: Optional[float]
    model_prob_raw: float
    model_prob_shrunk: Optional[float]
    market_prob: Optional[float]
    fair_odds_raw: Optional[float]
    edge_at_bet: Optional[float]
    edge_live: Optional[float]
    edge_shrunk_at_bet: Optional[float]
    edge_shrunk_live: Optional[float]
    ev_at_bet: Optional[float]
    ev_live: Optional[float]
    clv: Optional[float]
    recommended_stake_raw: Optional[float]
    warnings: List[str]
    details: Dict


def _parse_match_name(match: str) -> Optional[Tuple[str, str]]:
    if " vs " in match:
        left, right = match.split(" vs ", 1)
        return left.strip(), right.strip()
    return None


def _selection_prob(pred, bet_type: str, goal: Optional[float] = None) -> Optional[float]:
    if bet_type == "home":
        return pred.exec_prob_home
    if bet_type == "draw":
        return pred.exec_prob_draw
    if bet_type == "away":
        return pred.exec_prob_away
    if bet_type in ("rspf_home", "rspf_draw", "rspf_away"):
        if goal is None:
            return None
        probs = pred.handicap_prob(float(goal))
        return {
            "rspf_home": probs[0],
            "rspf_draw": probs[1],
            "rspf_away": probs[2],
        }[bet_type]
    return None


def _review_snapshot_payload(review: OrderReview) -> Dict:
    return {
        "reviewed_at": datetime.now().isoformat(timespec='seconds'),
        "status": review.status,
        "current_odds": review.current_odds,
        "model_prob_raw": review.model_prob_raw,
        "model_prob_shrunk": review.model_prob_shrunk,
        "market_prob": review.market_prob,
        "fair_odds_raw": review.fair_odds_raw,
        "edge_at_bet": review.edge_at_bet,
        "edge_live": review.edge_live,
        "edge_shrunk_at_bet": review.edge_shrunk_at_bet,
        "edge_shrunk_live": review.edge_shrunk_live,
        "ev_at_bet": review.ev_at_bet,
        "ev_live": review.ev_live,
        "clv": review.clv,
        "recommended_stake_raw": review.recommended_stake_raw,
        "warnings": list(review.warnings),
        "details": dict(review.details),
    }


def _review_decision_snapshot(review: OrderReview, detector: ValueDetector, bet: Bet) -> Dict:
    odds_for_decision = review.current_odds or bet.odds
    market_prob = review.market_prob if review.market_prob is not None else (1.0 / odds_for_decision if odds_for_decision > 1.0 else 0.0)
    model_for_decision = review.model_prob_shrunk if review.model_prob_shrunk is not None else review.model_prob_raw
    edge_ci = detector.edge_confidence_interval(model_for_decision, odds_for_decision)

    if bet.market == 'parlay':
        market_name = 'parlay'
        single_available = None
    elif bet.market in ('RSPF', 'asian_handicap'):
        market_name = 'RSPF'
        single_available = review.details.get('single_rqspf')
    else:
        market_name = '1X2'
        single_available = review.details.get('single_spf')

    calibration = detector.calibrator.calibrate(
        market=market_name,
        model_prob=model_for_decision,
        market_prob=market_prob,
        odds=odds_for_decision,
        bet_type=bet.bet_type,
        edge_significant=edge_ci.get('significant', False),
        is_single_available=single_available,
    )
    calibrated_edge = calibration.calibrated_prob * odds_for_decision - 1.0
    raw_edge = review.edge_live if review.edge_live is not None else review.edge_at_bet
    decision = detector.decision_engine.evaluate(
        market=market_name,
        bet_type=bet.bet_type,
        odds=odds_for_decision,
        raw_edge=raw_edge if raw_edge is not None else 0.0,
        calibrated_edge=calibrated_edge,
        reliability=calibration.reliability,
        prob_gap=abs(review.model_prob_raw - market_prob),
        edge_significant=edge_ci.get('significant', False),
        is_single_available=single_available,
        risk_notes=calibration.notes + list(review.warnings),
    )
    return {
        "scored_at": datetime.now().isoformat(timespec='seconds'),
        "score": decision.score,
        "grade": decision.grade,
        "action": decision.action,
        "market_regime": decision.market_regime,
        "stake_multiplier": decision.stake_multiplier,
        "reject_reason": decision.reject_reason,
        "notes": list(decision.notes),
        "calibrated_prob": calibration.calibrated_prob,
        "calibration_reliability": calibration.reliability,
        "odds_used": odds_for_decision,
        "market_prob_used": market_prob,
        "edge_live_calibrated": calibrated_edge,
    }


def _selection_live_odds(live: LiveMatch, bet_type: str) -> Tuple[Optional[float], Optional[float], Dict]:
    """Return (current_odds, market_prob, implied_map)."""
    if bet_type in ("home", "draw", "away") and live.spf_odds:
        implied = remove_vig_shin(live.spf_odds)
        return live.spf_odds[bet_type], implied[bet_type], implied

    if bet_type in ("rspf_home", "rspf_draw", "rspf_away") and live.rspf_odds:
        key = bet_type.replace("rspf_", "")
        implied = remove_vig_shin(live.rspf_odds)
        return live.rspf_odds[key], implied[key], implied

    return None, None, {}


def _review_single_bet(bet: Bet, predictor: PoissonPredictor,
                       bankroll: Bankroll, detector: ValueDetector,
                       live_matches: List[LiveMatch]) -> OrderReview:
    parsed = _parse_match_name(bet.match)
    warnings: List[str] = []
    details: Dict = {}
    if not parsed:
        return OrderReview(
            bet=bet, status="manual_review", current_odds=None, model_prob_raw=bet.model_prob,
            model_prob_shrunk=None, market_prob=None, fair_odds_raw=None,
            edge_at_bet=None, edge_live=None, edge_shrunk_at_bet=None,
            edge_shrunk_live=None, ev_at_bet=None, ev_live=None, clv=None,
            recommended_stake_raw=None, warnings=["cannot parse match name"], details={},
        )

    home, away = parsed
    pred = predictor.predict_match(home, away)
    live = find_live_match(live_matches, home, away)
    goal = live.goal if live else None
    model_p_raw = _selection_prob(pred, bet.bet_type, goal)

    if model_p_raw is None:
        return OrderReview(
            bet=bet, status="manual_review", current_odds=None, model_prob_raw=bet.model_prob,
            model_prob_shrunk=None, market_prob=None, fair_odds_raw=None,
            edge_at_bet=None, edge_live=None, edge_shrunk_at_bet=None,
            edge_shrunk_live=None, ev_at_bet=None, ev_live=None, clv=None,
            recommended_stake_raw=None,
            warnings=[f"unsupported bet_type {bet.bet_type}"], details={},
        )

    current_odds = None
    market_prob = None
    implied = {}
    if live:
        current_odds, market_prob, implied = _selection_live_odds(live, bet.bet_type)
        details["lottery_id"] = live.lottery_id
        details["match_time"] = live.match_time
        details["goal"] = live.goal
        details["single_spf"] = live.single_spf
        details["single_rqspf"] = live.single_rqspf
    else:
        warnings.append("match not found in live API snapshot")

    model_p_shrunk = None
    if market_prob is not None:
        model_p_shrunk, shrinkage = detector.shrinkage_prob(model_p_raw, market_prob)
        details["shrinkage_pct"] = shrinkage

    edge_at_bet = model_p_raw * bet.odds - 1.0
    edge_live = model_p_raw * current_odds - 1.0 if current_odds else None
    edge_shrunk_at_bet = model_p_shrunk * bet.odds - 1.0 if model_p_shrunk is not None else None
    edge_shrunk_live = model_p_shrunk * current_odds - 1.0 if model_p_shrunk is not None and current_odds else None
    clv = (bet.odds / current_odds - 1.0) if current_odds else None

    # Reuse ValueDetector's current sizing discipline rather than the
    # historical ticket confidence.  This makes post-loss calibration changes
    # visible in --review-orders immediately.
    market_prob_for_risk = market_prob if market_prob is not None else 1.0 / bet.odds
    model_p_for_sizing = model_p_shrunk if model_p_shrunk is not None else model_p_raw
    sizing_edge = model_p_for_sizing * bet.odds - 1.0
    sizing_market = 'asian_handicap' if bet.bet_type.startswith('rspf_') else '1X2'
    edge_ci = detector.edge_confidence_interval(model_p_for_sizing, bet.odds)
    base_confidence = detector._confidence(sizing_edge, sizing_market)
    adjusted_confidence, confidence_notes = detector._risk_adjusted_confidence(
        base_confidence=base_confidence,
        market_odds=bet.odds,
        model_p_raw=model_p_raw,
        market_imp=market_prob_for_risk,
        edge_ci=edge_ci,
    )
    risk_mult, risk_notes = detector._risk_multiplier(
        pred=pred,
        bet_type=bet.bet_type,
        market_odds=bet.odds,
        model_p_raw=model_p_raw,
        market_imp=market_prob_for_risk,
        edge_ci=edge_ci,
    )
    stake, _, analysis = bankroll.recommended_stake(
        model_p_for_sizing, bet.odds, adjusted_confidence, bet_date=bet.date)
    stake *= risk_mult
    details["sizing_confidence_base"] = base_confidence
    details["sizing_confidence_adjusted"] = adjusted_confidence
    details["sizing_risk_multiplier"] = risk_mult

    if current_odds and clv is not None and clv < -0.02:
        warnings.append("negative CLV: current odds better than ticket odds")
    if market_prob is not None and abs(model_p_raw - market_prob) > detector.MAX_PROB_GAP_HIGH_ODDS:
        warnings.append("large model-market probability gap")
    if bet.odds >= detector.LONGSHOT_ODDS:
        warnings.append("longshot ticket; model calibration risk is high")
    for note in confidence_notes + risk_notes:
        warnings.append(note)

    review = OrderReview(
        bet=bet,
        status="ok" if not warnings else "watch",
        current_odds=current_odds,
        model_prob_raw=model_p_raw,
        model_prob_shrunk=model_p_shrunk,
        market_prob=market_prob,
        fair_odds_raw=1.0 / model_p_raw if model_p_raw > 0 else None,
        edge_at_bet=edge_at_bet,
        edge_live=edge_live,
        edge_shrunk_at_bet=edge_shrunk_at_bet,
        edge_shrunk_live=edge_shrunk_live,
        ev_at_bet=bet.stake * edge_at_bet,
        ev_live=bet.stake * edge_live if edge_live is not None else None,
        clv=clv,
        recommended_stake_raw=stake,
        warnings=warnings,
        details=details,
    )
    bankroll.update_review_snapshot(bet, _review_snapshot_payload(review), persist=False)
    bankroll.update_decision_snapshot(bet, _review_decision_snapshot(review, detector, bet), persist=False)
    return review


def _review_parlay_2x1(bet: Bet, predictor: PoissonPredictor,
                       bankroll: Bankroll, detector: ValueDetector,
                       live_matches: List[LiveMatch]) -> OrderReview:
    warnings = []
    if bet.legs:
        structured_legs = bet.legs
    elif "Germany -3" in bet.match and "Australia" in bet.match:
        warnings.append("parlay legs inferred from legacy free-text ticket")
        structured_legs = [
            {"home": "Germany", "away": "Curacao", "bet_type": "rspf_home", "goal": -3.0},
            {"home": "Australia", "away": "Turkiye", "bet_type": "home"},
        ]
    else:
        return OrderReview(
            bet=bet, status="manual_review", current_odds=None, model_prob_raw=bet.model_prob,
            model_prob_shrunk=None, market_prob=None, fair_odds_raw=None,
            edge_at_bet=None, edge_live=None, edge_shrunk_at_bet=None,
            edge_shrunk_live=None, ev_at_bet=None, ev_live=None, clv=None,
            recommended_stake_raw=None, warnings=["cannot parse parlay legs"], details={},
        )

    raw_prob = 1.0
    shrunk_prob = 1.0
    live_odds_product = 1.0
    legs_out = []
    for leg in structured_legs:
        home = leg.get("home")
        away = leg.get("away")
        bet_type = leg.get("bet_type")
        stored_goal = leg.get("goal")
        # v5: support legs stored with 'match' field (e.g. "Austria vs Jordan")
        if (not home or not away) and leg.get("match"):
            parsed_leg = _parse_match_name(str(leg["match"]))
            if parsed_leg:
                home, away = parsed_leg
        if not home or not away or not bet_type:
            warnings.append(f"malformed parlay leg skipped: {leg}")
            continue
        pred = predictor.predict_match(home, away)
        live = find_live_match(live_matches, home, away)
        if not live:
            warnings.append(f"{home} vs {away} not found in live API")
            continue
        leg_goal = stored_goal if stored_goal is not None else live.goal
        p_raw = _selection_prob(pred, bet_type, leg_goal)
        cur_odds, mkt_prob, implied = _selection_live_odds(live, bet_type)
        if p_raw is None or cur_odds is None or mkt_prob is None:
            warnings.append(f"{home} vs {away} leg market unavailable")
            continue
        p_shrunk, shrinkage = detector.shrinkage_prob(p_raw, mkt_prob)
        if cur_odds >= detector.LONGSHOT_ODDS:
            warnings.append(
                f"{home} vs {away} parlay leg is longshot @{cur_odds:.2f}; "
                "calibration risk compounds in parlay"
            )
        raw_prob *= p_raw
        shrunk_prob *= p_shrunk
        live_odds_product *= cur_odds
        legs_out.append({
            "match": f"{home} vs {away}",
            "bet_type": bet_type,
            "goal": leg_goal,
            "odds": cur_odds,
            "model_prob_raw": p_raw,
            "market_prob": mkt_prob,
            "model_prob_shrunk": p_shrunk,
            "edge_raw": p_raw * cur_odds - 1.0,
            "edge_shrunk": p_shrunk * cur_odds - 1.0,
            "shrinkage_pct": shrinkage,
        })

    if not legs_out:
        raw_prob = bet.model_prob
        shrunk_prob = None
        live_odds_product = None

    edge_at_bet = raw_prob * bet.odds - 1.0
    edge_live = raw_prob * live_odds_product - 1.0 if live_odds_product else None
    edge_shrunk_at_bet = shrunk_prob * bet.odds - 1.0 if shrunk_prob is not None else None
    edge_shrunk_live = shrunk_prob * live_odds_product - 1.0 if shrunk_prob is not None and live_odds_product else None

    warnings.append("parlay variance is high; avoid adding exposure until CLV/sample validates model")

    review = OrderReview(
        bet=bet,
        status="watch",
        current_odds=live_odds_product,
        model_prob_raw=raw_prob,
        model_prob_shrunk=shrunk_prob,
        market_prob=None,
        fair_odds_raw=1.0 / raw_prob if raw_prob > 0 else None,
        edge_at_bet=edge_at_bet,
        edge_live=edge_live,
        edge_shrunk_at_bet=edge_shrunk_at_bet,
        edge_shrunk_live=edge_shrunk_live,
        ev_at_bet=bet.stake * edge_at_bet,
        ev_live=bet.stake * edge_live if edge_live is not None else None,
        clv=(bet.odds / live_odds_product - 1.0) if live_odds_product else None,
        recommended_stake_raw=None,
        warnings=warnings,
        details={"legs": legs_out},
    )
    bankroll.update_review_snapshot(bet, _review_snapshot_payload(review), persist=False)
    bankroll.update_decision_snapshot(bet, _review_decision_snapshot(review, detector, bet), persist=False)
    return review


def review_pending_orders(bankroll: Bankroll, predictor: PoissonPredictor,
                          detector: ValueDetector,
                          live_matches: List[LiveMatch],
                          *,
                          persist: bool = True) -> List[OrderReview]:
    reviews: List[OrderReview] = []
    for bet in bankroll.pending_bets:
        if bet.market == "parlay" or bet.bet_type.startswith("parlay"):
            reviews.append(_review_parlay_2x1(bet, predictor, bankroll, detector, live_matches))
        else:
            reviews.append(_review_single_bet(bet, predictor, bankroll, detector, live_matches))
    if reviews and persist:
        bankroll.save()
    return reviews
