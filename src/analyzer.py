"""
Value Detector & Pick Generator v2
====================================
Multi-market value detection with advanced vig removal.

New in v2:
  - Shin's method for vig removal (handles favorite-longshot bias)
  - Multi-market: 1X2, Over/Under, BTTS, Asian Handicap
  - Calibrated confidence based on edge magnitude and market efficiency
  - Correlation-aware daily exposure management
  - Market-by-market edge thresholds
"""

import json
from typing import List, Dict, Optional, Tuple, Any
from dataclasses import dataclass, field
from datetime import datetime

import math

from predictor import PoissonPredictor, MatchPrediction
from bankroll import Bankroll
from calibration import ProbabilityCalibrator
from decision_engine import DecisionEngine
from portfolio import PortfolioOptimizer


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------

@dataclass
class ValueBet:
    """A detected value betting opportunity."""
    date: str
    match: str
    bet_type: str              # 'home', 'draw', 'away', 'over_2.5', 'under_2.5', 'btts_yes', etc.
    market: str                # '1X2', 'over_under', 'btts', 'asian_handicap'
    odds: float
    model_prob: float
    implied_prob: float        # De-vigged market implied probability
    edge: float                # Expected value
    fair_odds: float
    recommended_stake: float
    confidence: str            # 'high', 'medium', 'low'
    analysis: str
    probability_layer: str = 'exec'
    market_prob_source: str = 'de_vig'
    market_prob_quality: str = 'de_vigged'
    raw_details: Dict = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Vig removal methods
# ---------------------------------------------------------------------------

def remove_vig_multiplicative(odds: Dict[str, float]) -> Dict[str, float]:
    """
    Multiplicative vig removal (simple, symmetric).

    Works well when the market is balanced, but can misprice longshots
    because it assumes vig is distributed proportionally.
    """
    implied = {k: 1.0 / v for k, v in odds.items()}
    overround = sum(implied.values())
    if overround <= 0:
        return implied
    return {k: v / overround for k, v in implied.items()}


def remove_vig_shin(odds: Dict[str, float], max_iter: int = 100,
                     tol: float = 1e-10) -> Dict[str, float]:
    """
    Shin's (1993) method for vig removal.

    Shin's model accounts for insider trading / information asymmetry.
    It produces more accurate true probabilities, especially for:
      - Markets with favorite-longshot bias
      - Three-outcome markets (1X2) where vig isn't symmetric

    The model: market odds reflect P(true) adjusted for a fraction z of
    informed insiders. We solve for z iteratively, then back out P(true).

    Algorithm:
      1. For a candidate z ∈ [0, 1), compute:
           P_i = sqrt(z^2 + 4*(1-z)*implied_i^2 / sum(implied_j)) - z
           then normalize
      2. Find z such that sum(1/odds_i * P_i) = 1
      3. Return P_i as true probabilities
    """
    if not odds:
        return {}

    keys = list(odds.keys())

    # Raw implied probabilities
    implied = {k: 1.0 / v for k, v in odds.items()}
    implied_sum = sum(implied.values())

    # If overround is very small, Shin's method degenerates
    if implied_sum <= 1.001:
        return implied

    # Binary search for z
    z_lo, z_hi = 0.0, 1.0 - 1e-9

    def shin_probs(z: float) -> Dict[str, float]:
        """Compute Shin probabilities for a given z."""
        probs = {}
        for k in keys:
            imp = implied[k]
            term = math.sqrt(
                max(0, z ** 2 + 4.0 * (1.0 - z) * imp ** 2 / implied_sum)
            )
            probs[k] = (term - z) / (2.0 * (1.0 - z)) if (1.0 - z) > 1e-15 else imp / implied_sum
        # Normalize
        total = sum(probs.values())
        if total > 0:
            probs = {k: v / total for k, v in probs.items()}
        return probs

    def shin_residual(z: float) -> float:
        """Should be 1.0 when z is correct."""
        probs = shin_probs(z)
        return sum(1.0 / odds[k] * probs[k] for k in keys)

    # Check if z=0 works (no inside information)
    if shin_residual(0.0) >= 1.0:
        # z = 0 is the solution
        return shin_probs(0.0)

    # Binary search with convergence guard
    converged = False
    for _ in range(max_iter):
        z_mid = (z_lo + z_hi) / 2.0
        resid = shin_residual(z_mid)

        if abs(resid - 1.0) < tol:
            converged = True
            break

        if resid > 1.0:
            z_lo = z_mid
        else:
            z_hi = z_mid

    z_final = (z_lo + z_hi) / 2.0
    if not converged:
        # Shin didn't converge — fall back to multiplicative vig removal
        return remove_vig_multiplicative(odds)

    return shin_probs(z_final)


def remove_vig_power(odds: Dict[str, float], max_iter: int = 100,
                     tol: float = 1e-10) -> Dict[str, float]:
    """
    Power method for vig removal.

    Assumes bookmaker applies a power function to true probabilities:
      implied_i = P_i^k / sum(P_j^k)

    More robust than multiplicative for three-outcome markets.
    """
    implied = {k: 1.0 / v for k, v in odds.items()}
    implied_sum = sum(implied.values())

    if implied_sum <= 1.001:
        return implied

    k_lo, k_hi = 0.5, 2.0

    # Expand search range if needed
    test_lo = sum(v ** (1.0 / k_lo) for v in implied.values())
    test_hi = sum(v ** (1.0 / k_hi) for v in implied.values())

    for _ in range(20):
        if test_lo < 1.0:
            k_lo /= 2.0
            test_lo = sum(v ** (1.0 / k_lo) for v in implied.values())
        else:
            break

    for _ in range(20):
        if test_hi > 1.0:
            k_hi *= 2.0
            test_hi = sum(v ** (1.0 / k_hi) for v in implied.values())
        else:
            break

    for _ in range(max_iter):
        k_mid = (k_lo + k_hi) / 2.0
        test = sum(v ** (1.0 / k_mid) for v in implied.values())

        if abs(test - 1.0) < tol:
            break

        if test < 1.0:
            k_hi = k_mid
        else:
            k_lo = k_mid

    exponent = (k_lo + k_hi) / 2.0
    raw = {key: value ** (1.0 / exponent) for key, value in implied.items()}
    total = sum(raw.values())
    return {key: value / total for key, value in raw.items()}


# ---------------------------------------------------------------------------
# Value Detector
# ---------------------------------------------------------------------------

class ValueDetector:
    """Multi-market value detection with advanced vig removal."""

    # Edge thresholds by market (some markets are more efficient than others)
    MARKET_MIN_EDGE = {
        '1X2': 0.020,
        'over_under': 0.025,
        'btts': 0.030,
        'asian_handicap': 0.015,
    }

    HIGH_EDGE = 0.10              # 10%+ = high confidence
    MEDIUM_EDGE = 0.05            # 5%+ = medium
    LOW_EDGE = 0.02               # 2%+ = low (default for 1X2)

    OU_THRESHOLD = 2.5            # Default over/under line

    # Bayesian shrinkage: blend model probability toward market-implied
    # weight=0 means pure model, weight=1 means pure market
    # v5: Bayesian shrinkage toward market-implied probability.
    # With N_eff=32 (aggressive), the model has a small effective sample size,
    # so shrinkage toward the market (which aggregates global information) is
    # more important than in v4.x.  Market prior strength=30 gives market ~48%
    # weight for a new model, decreasing as settled bets accumulate.
    SHRINKAGE_WEIGHT = 0.25        # 25% market weight in Beta-binomial blend
    SHRINKAGE_PRIOR_STRENGTH = 30  # Pseudo-counts for market prior

    # Edge confidence interval
    EDGE_CI_LEVEL = 0.80           # 80% confidence interval on edge estimates
    EDGE_MIN_SNR = 1.5             # Minimum signal-to-noise ratio for edge believability

    # Risk filters for model-vs-market disagreement.
    REQUIRE_SIGNIFICANT_EDGE = False   # keep opportunities visible, but annotate weak CI
    MAX_PROB_GAP_HIGH_ODDS = 0.12      # raw model-market gap before stake haircut
    LONGSHOT_ODDS = 4.0
    ULTRA_LONGSHOT_ODDS = 10.0     # Added per audit: tier 3 for extreme longshots
    LONGSHOT_STAKE_MULT = 0.50
    EXTREME_LONGSHOT_STAKE_MULT = 0.30
    ULTRA_LONGSHOT_STAKE_MULT = 0.15  # Added: Kelly × 0.15 for 10x+
    EDGE_NOT_SIGNIFICANT_STAKE_MULT = 0.70
    ELO_LONGSHOT_STAKE_MULT = 0.50
    ELO_LONGSHOT_THRESHOLD = 120
    LONGSHOT_MAX_CONFIDENCE = 'medium'
    EXTREME_LONGSHOT_MAX_CONFIDENCE = 'low'
    ULTRA_LONGSHOT_MAX_CONFIDENCE = 'low'  # Added: 10x+ always capped low
    WEAK_CI_MAX_CONFIDENCE = 'medium'

    def __init__(self, predictor: PoissonPredictor, bankroll: Bankroll,
                 vig_method: str = 'shin'):
        """
        Args:
            predictor: PoissonPredictor instance
            bankroll: Bankroll instance
            vig_method: 'shin', 'power', or 'multiplicative'
        """
        self.predictor = predictor
        self.bankroll = bankroll
        self.vig_method = vig_method

        self._vig_fn = {
            'shin': remove_vig_shin,
            'power': remove_vig_power,
            'multiplicative': remove_vig_multiplicative,
        }[vig_method]
        self.calibrator = ProbabilityCalibrator()
        self.decision_engine = DecisionEngine(bankroll)

    # ------------------------------------------------------------------
    # Vig removal
    # ------------------------------------------------------------------

    def implied_probabilities(self, odds: Dict[str, float]) -> Dict[str, float]:
        """Remove vig from market odds using configured method."""
        return self._vig_fn(odds)

    # ------------------------------------------------------------------
    # Bayesian shrinkage & Edge confidence
    # ------------------------------------------------------------------

    def shrinkage_prob(self, model_prob: float, market_implied: float) -> Tuple[float, float]:
        """
        Bayesian shrinkage of model probability toward market-implied.

        Uses Beta-binomial conjugate prior centered on market probability.
        prior_alpha = market_implied * prior_strength
        prior_beta = (1 - market_implied) * prior_strength
        posterior_mean = (prior_alpha + model_prob * n_eff) / (prior_strength + n_eff)

        Returns (shrunken_prob, shrinkage_pct) where shrinkage_pct shows how much
        the model was pulled toward the market.
        """
        prior_strength = self.SHRINKAGE_PRIOR_STRENGTH
        prior_alpha = market_implied * prior_strength
        prior_beta = (1.0 - market_implied) * prior_strength

        # Model weight: treat model_prob as observation with effective sample size
        model_n = prior_strength * (1.0 - self.SHRINKAGE_WEIGHT) / self.SHRINKAGE_WEIGHT

        posterior_alpha = prior_alpha + model_prob * model_n
        posterior_beta = prior_beta + (1.0 - model_prob) * model_n
        posterior_mean = posterior_alpha / (posterior_alpha + posterior_beta)

        # How much did we move?
        raw_diff = abs(model_prob - market_implied)
        if raw_diff > 0.001:
            shrinkage_pct = 1.0 - abs(posterior_mean - model_prob) / raw_diff
        else:
            shrinkage_pct = 0.0

        return posterior_mean, shrinkage_pct

    def edge_confidence_interval(self, model_prob: float, odds: float,
                                  n_eff: int = 128) -> Dict:
        """
        Compute approximate confidence interval for edge estimate.

        Edge = p * odds - 1
        Var(Edge) = odds^2 * Var(p)
        Var(p) ≈ p(1-p) / n_eff  (binomial sampling variance)

        Returns dict with CI bounds, standard error, and signal-to-noise ratio.
        """
        edge = model_prob * odds - 1.0
        se_p = math.sqrt(model_prob * (1.0 - model_prob) / n_eff)
        se_edge = odds * se_p

        # z-score for confidence level
        z = 1.28  # 80% CI (two-sided: 10% each tail)
        if self.EDGE_CI_LEVEL >= 0.90:
            z = 1.645
        elif self.EDGE_CI_LEVEL >= 0.95:
            z = 1.96

        ci_lower = edge - z * se_edge
        ci_upper = edge + z * se_edge
        snr = abs(edge) / se_edge if se_edge > 0 else 0.0

        return {
            'edge': edge,
            'se_edge': se_edge,
            'ci_lower': ci_lower,
            'ci_upper': ci_upper,
            'snr': snr,
            'significant': snr >= self.EDGE_MIN_SNR and ci_lower > 0,
            'ci_level': self.EDGE_CI_LEVEL,
        }

    # ------------------------------------------------------------------
    # Match schedule validation
    # ------------------------------------------------------------------

    @staticmethod
    def load_schedule(matches_path: str = 'data/matches.json') -> Dict:
        """Load the match schedule for validation."""
        with open(matches_path, 'r', encoding='utf-8') as f:
            return json.load(f)

    @staticmethod
    def validate_match(home: str, away: str, date: str = None,
                       matches_path: str = 'data/matches.json') -> Tuple[bool, str]:
        """
        Validate that a match exists in the official schedule.
        Returns (is_valid, message).
        """
        schedule = ValueDetector.load_schedule(matches_path)
        scheduled = [(m['home'], m['away'], m['date']) for m in schedule['matches']]

        # Check exact match
        if (home, away, date) in scheduled:
            return True, f"Match {home} vs {away} on {date} confirmed in schedule."

        # Check without date
        home_away_matches = [(h, a) for h, a, d in scheduled if (h == home and a == away)]
        if home_away_matches:
            dates = [d for h, a, d in scheduled if h == home and a == away]
            return True, f"Match found but on different date(s): {dates}"

        # Check reversed (away team listed as home)
        reversed_matches = [(h, a, d) for h, a, d in scheduled if h == away and a == home]
        if reversed_matches:
            if date and any(d == date for _, _, d in reversed_matches):
                return True, f"Match found as {away} vs {home} on {date} (reversed)."
            return False, f"Match NOT in schedule. Found reversed: {away} vs {home}."

        # Fuzzy check
        for h, a, d in scheduled:
            if (home.lower() in h.lower() or h.lower() in home.lower()) and \
               (away.lower() in a.lower() or a.lower() in away.lower()):
                return False, f"Match NOT exact. Similar found: {h} vs {a} on {d}."

        return False, f"Match {home} vs {away} NOT found in official schedule."

    # ------------------------------------------------------------------
    # Single-match analysis
    # ------------------------------------------------------------------

    def analyze_match(self, match: Dict) -> List[ValueBet]:
        """Analyze one match for value across all supported markets."""
        home = match['home']
        away = match['away']
        odds_1x2 = match.get('odds')
        date = match['date']

        context = {
            'venue_name': match.get('venue', ''),
            'group': match.get('group', ''),
            'matchday': match.get('matchday', 1),
            'standings': match.get('standings'),
        }

        # --- Model prediction ---
        pred_context = context if getattr(self.predictor, 'use_context', False) else None
        pred = self.predictor.predict_match(home, away, context=pred_context)

        value_bets: List[ValueBet] = []

        # ==================================================================
        # 1X2 Market
        # ==================================================================
        if odds_1x2:
            value_bets.extend(self._analyze_1x2_market(match, pred, odds_1x2, '1X2'))

        # ==================================================================
        # 竞彩让球胜平负 / RSPF 3-way handicap
        # ==================================================================
        if 'rspf' in match:
            value_bets.extend(self._analyze_rspf_market(match, pred))

        # ==================================================================
        # Over/Under 2.5 Market (if we can infer market odds)
        # ==================================================================
        # Note: OU odds aren't in our data file, but we can still compute
        # model probabilities. If OU odds were available:
        if 'over_under' in match.get('odds_extra', {}):
            ou_odds = match['odds_extra']['over_under']
            ou_pred = pred.over_under[self.OU_THRESHOLD]

            for side, model_p, mkt_odds_key in [
                ('over_2.5', ou_pred[0], 'over'),
                ('under_2.5', ou_pred[1], 'under'),
            ]:
                mkt_odds = ou_odds.get(mkt_odds_key, 0)
                if mkt_odds <= 1.0:
                    continue

                edge = model_p * mkt_odds - 1.0
                min_edge = self.MARKET_MIN_EDGE['over_under']
                if edge < min_edge:
                    continue

                confidence = self._confidence(edge, 'over_under')
                stake, _, _ = self.bankroll.recommended_stake(model_p, mkt_odds, confidence)

                if stake > 0:
                    value_bets.append(ValueBet(
                        date=date,
                        match=f"{home} vs {away}",
                        bet_type=side,
                        market='over_under',
                        odds=mkt_odds,
                        model_prob=model_p,
                        implied_prob=1.0 / mkt_odds,  # approximate
                        edge=edge,
                        fair_odds=1.0 / model_p if model_p > 0 else 999,
                        recommended_stake=stake,
                        confidence=confidence,
                        analysis=f"Edge: {edge:.1%} | Model OU prob: {model_p:.1%}",
                    ))

        return value_bets

    def _analyze_1x2_market(self, match: Dict, pred: MatchPrediction,
                            odds_1x2: Dict[str, float], market_name: str) -> List[ValueBet]:
        implied_1x2 = self.implied_probabilities(odds_1x2)
        outcomes_1x2 = [
            ('home', pred.exec_prob_home, odds_1x2['home'], implied_1x2['home'],
             pred.exec_fair_odds_home, pred.home),
            ('draw', pred.exec_prob_draw, odds_1x2['draw'], implied_1x2['draw'],
             pred.exec_fair_odds_draw, 'Draw'),
            ('away', pred.exec_prob_away, odds_1x2['away'], implied_1x2['away'],
             pred.exec_fair_odds_away, pred.away),
        ]

        bets: List[ValueBet] = []
        for bet_type, model_p_raw, market_odds, market_imp, fair_odds, label in outcomes_1x2:
            vb = self._build_value_bet(
                match=match,
                pred=pred,
                bet_type=bet_type,
                market=market_name,
                model_p_raw=model_p_raw,
                market_odds=market_odds,
                market_imp=market_imp,
                fair_odds=fair_odds,
                min_edge=self.MARKET_MIN_EDGE['1X2'],
                implied_map=implied_1x2,
            )
            if vb:
                bets.append(vb)
        return bets

    def _analyze_rspf_market(self, match: Dict, pred: MatchPrediction) -> List[ValueBet]:
        rspf_odds = match['rspf']
        handicap = float(match.get('goal', 0))
        probs = pred.handicap_prob(handicap)
        implied = self.implied_probabilities(rspf_odds)

        outcomes = [
            ('rspf_home', probs[0], rspf_odds['home'], implied['home']),
            ('rspf_draw', probs[1], rspf_odds['draw'], implied['draw']),
            ('rspf_away', probs[2], rspf_odds['away'], implied['away']),
        ]

        bets: List[ValueBet] = []
        for bet_type, model_p_raw, market_odds, market_imp in outcomes:
            vb = self._build_value_bet(
                match=match,
                pred=pred,
                bet_type=bet_type,
                market='RSPF',
                model_p_raw=model_p_raw,
                market_odds=market_odds,
                market_imp=market_imp,
                fair_odds=1.0 / model_p_raw if model_p_raw > 0 else 999,
                min_edge=self.MARKET_MIN_EDGE['asian_handicap'],
                implied_map=implied,
                extra_details={'handicap': handicap, 'rspf_probs': probs},
            )
            if vb:
                bets.append(vb)
        return bets

    def _build_value_bet(self, match: Dict, pred: MatchPrediction, bet_type: str,
                         market: str, model_p_raw: float, market_odds: float,
                         market_imp: float, fair_odds: float, min_edge: float,
                         implied_map: Dict[str, float],
                         extra_details: Optional[Dict] = None) -> Optional[ValueBet]:
        model_p_shrunk, shrinkage = self.shrinkage_prob(model_p_raw, market_imp)
        raw_edge = model_p_raw * market_odds - 1.0
        shrunk_edge = model_p_shrunk * market_odds - 1.0
        edge_ci = self.edge_confidence_interval(model_p_shrunk, market_odds)
        risk_mult, risk_notes = self._risk_multiplier(
            pred=pred,
            bet_type=bet_type,
            market_odds=market_odds,
            model_p_raw=model_p_raw,
            market_imp=market_imp,
            edge_ci=edge_ci,
        )
        single_available = None
        if market == '1X2':
            single_available = match.get('single_spf')
        elif market == 'RSPF':
            single_available = match.get('single_rqspf')

        calibration = self.calibrator.calibrate(
            market=market,
            model_prob=model_p_shrunk,
            market_prob=market_imp,
            odds=market_odds,
            bet_type=bet_type,
            edge_significant=edge_ci.get('significant', False),
            is_single_available=single_available,
        )
        model_p = calibration.calibrated_prob
        edge = model_p * market_odds - 1.0

        if edge < min_edge:
            return None
        if self.REQUIRE_SIGNIFICANT_EDGE and not edge_ci['significant']:
            return None

        base_confidence = self._confidence(edge, 'asian_handicap' if market == 'RSPF' else '1X2')
        confidence, confidence_notes = self._risk_adjusted_confidence(
            base_confidence=base_confidence,
            market_odds=market_odds,
            model_p_raw=model_p_raw,
            market_imp=market_imp,
            edge_ci=edge_ci,
        )
        if confidence_notes:
            risk_notes.extend(confidence_notes)
        decision = self.decision_engine.evaluate(
            market=market,
            bet_type=bet_type,
            odds=market_odds,
            raw_edge=raw_edge,
            calibrated_edge=edge,
            reliability=calibration.reliability,
            prob_gap=abs(model_p_raw - market_imp),
            edge_significant=edge_ci.get('significant', False),
            is_single_available=single_available,
            risk_notes=calibration.notes + risk_notes,
            book_snapshot=match.get('book_snapshot'),
        )
        stake, edge_pct, analysis_dict = self.bankroll.recommended_stake(
            model_p, market_odds, confidence, bet_date=match.get('date'))
        stake *= risk_mult * decision.stake_multiplier

        # Execution floor removed per audit: forcing bets the Kelly model rejects
        # as too small is negative-EV.  If Kelly says "not worth it", don't bet.
        if stake < self.bankroll.MIN_BET:
            return None
        if decision.action == 'reject':
            return None

        details = {
            'expected_goals': (pred.expected_goals_home, pred.expected_goals_away),
            'elo_diff': pred.elo_diff,
            'probability_layer': 'exec' if market == '1X2' else 'raw',
            'model_prob_raw': model_p_raw,
            'model_prob_shrunk': model_p_shrunk,
            'model_prob_calibrated': model_p,
            'shrinkage_pct': shrinkage,
            'calibration_reliability': calibration.reliability,
            'calibration_model_weight': calibration.model_weight,
            'calibration_market_weight': calibration.market_weight,
            'calibration_notes': calibration.notes,
            'edge_ci': edge_ci,
            'raw_edge': raw_edge,
            'shrunk_edge': shrunk_edge,
            'calibrated_edge': edge,
            'risk_multiplier': risk_mult,
            'risk_notes': risk_notes,
            'decision_score': decision.score,
            'decision_grade': decision.grade,
            'decision_action': decision.action,
            'decision_market_regime': decision.market_regime,
            'decision_stake_multiplier': decision.stake_multiplier,
            'decision_notes': decision.notes,
            'reject_reason': decision.reject_reason,
            'lottery_id': match.get('lottery_id'),
            'single_spf': match.get('single_spf'),
            'single_rqspf': match.get('single_rqspf'),
        }
        details.update({f'implied_{k}': v for k, v in implied_map.items()})
        if extra_details:
            details.update(extra_details)

        return ValueBet(
            date=match.get('date', ''),
            match=f"{pred.home} vs {pred.away}",
            bet_type=bet_type,
            market=market,
            odds=market_odds,
            model_prob=model_p,
            implied_prob=market_imp,
            edge=edge,
            fair_odds=1.0 / model_p if model_p > 0 else 999,
            recommended_stake=stake,
            confidence=confidence,
            probability_layer='exec' if market == '1X2' else 'raw',
            market_prob_source='de_vig',
            market_prob_quality='de_vigged',
            analysis=self._build_1x2_analysis(
                pred, bet_type, model_p, market_imp, edge, market_odds,
                fair_odds, edge_ci, model_p_raw, shrinkage, market,
                calibration.notes + risk_notes + decision.notes,
            ),
            raw_details=details,
        )

    def analyze_all_matches(self, matches_path: str = 'data/matches.json') -> List[ValueBet]:
        """Analyze all scheduled matches and return value bets."""
        with open(matches_path, 'r', encoding='utf-8') as f:
            data = json.load(f)

        all_value_bets = []
        for match in data['matches']:
            value_bets = self.analyze_match(match)
            all_value_bets.extend(value_bets)

        all_value_bets.sort(
            key=lambda x: (x.raw_details.get('decision_score', 0.0), x.edge),
            reverse=True,
        )
        return all_value_bets

    def analyze_matches(self, matches: List[Dict]) -> List[ValueBet]:
        """Analyze an already-loaded list of match dicts."""
        all_value_bets: List[ValueBet] = []
        for match in matches:
            all_value_bets.extend(self.analyze_match(match))
        all_value_bets.sort(
            key=lambda x: (x.raw_details.get('decision_score', 0.0), x.edge),
            reverse=True,
        )
        return all_value_bets

    def build_manual_decision_snapshot(self, *,
                                       match: str,
                                       bet_type: str,
                                       market: str,
                                       odds: float,
                                       model_prob_raw: float,
                                       confidence_hint: str = 'low',
                                       bet_date: Optional[str] = None,
                                       book_snapshot: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """
        Build a decision snapshot for manually recorded tickets.

        This keeps manual `--place-bet` records compatible with the same
        calibration / decision / replay analytics used by auto-generated picks.
        """
        market_key = self._normalize_market_name(market)
        market_prob, market_prob_source, market_prob_quality = self._infer_market_probability(
            market=market_key,
            bet_type=bet_type,
            odds=odds,
            book_snapshot=book_snapshot,
        )
        model_p_shrunk, shrinkage = self.shrinkage_prob(model_prob_raw, market_prob)
        edge_ci = self.edge_confidence_interval(model_p_shrunk, odds)
        single_available = self._infer_single_available(market_key, book_snapshot)

        calibration = self.calibrator.calibrate(
            market=market_key,
            model_prob=model_p_shrunk,
            market_prob=market_prob,
            odds=odds,
            bet_type=bet_type,
            edge_significant=edge_ci.get('significant', False),
            is_single_available=single_available,
        )
        calibrated_prob = calibration.calibrated_prob
        raw_edge = model_prob_raw * odds - 1.0
        shrunk_edge = model_p_shrunk * odds - 1.0
        calibrated_edge = calibrated_prob * odds - 1.0

        base_confidence = confidence_hint or self._confidence(calibrated_edge, 'asian_handicap' if market_key == 'RSPF' else market_key)
        confidence, confidence_notes = self._risk_adjusted_confidence(
            base_confidence=base_confidence,
            market_odds=odds,
            model_p_raw=model_prob_raw,
            market_imp=market_prob,
            edge_ci=edge_ci,
        )

        pred = self._predict_from_match_name(match)
        risk_mult = 1.0
        risk_notes: List[str] = []
        if pred is not None:
            risk_mult, risk_notes = self._risk_multiplier(
                pred=pred,
                bet_type=bet_type,
                market_odds=odds,
                model_p_raw=model_prob_raw,
                market_imp=market_prob,
                edge_ci=edge_ci,
            )

        decision = self.decision_engine.evaluate(
            market=market_key,
            bet_type=bet_type,
            odds=odds,
            raw_edge=raw_edge,
            calibrated_edge=calibrated_edge,
            reliability=calibration.reliability,
            prob_gap=abs(model_prob_raw - market_prob),
            edge_significant=edge_ci.get('significant', False),
            is_single_available=single_available,
            risk_notes=calibration.notes + confidence_notes + risk_notes,
            book_snapshot=book_snapshot,
        )
        stake, _, _ = self.bankroll.recommended_stake(
            calibrated_prob, odds, confidence, bet_date=bet_date
        )
        stake *= risk_mult * decision.stake_multiplier
        # No execution floor — if Kelly says don't bet, don't bet.

        return {
            'scored_at': datetime.now().isoformat(timespec='seconds'),
            'score': decision.score,
            'grade': decision.grade,
            'action': decision.action,
            'market_regime': decision.market_regime,
            'regime': decision.market_regime,
            'stake_multiplier': decision.stake_multiplier,
            'reject_reason': decision.reject_reason,
            'notes': calibration.notes + confidence_notes + risk_notes + decision.notes,
            'market_prob': market_prob,
            'market_prob_source': market_prob_source,
            'market_prob_quality': market_prob_quality,
            'raw_prob': model_prob_raw,
            'shrunk_prob': model_p_shrunk,
            'calibrated_prob': calibrated_prob,
            'shrinkage_pct': shrinkage,
            'calibration_reliability': calibration.reliability,
            'raw_edge': raw_edge,
            'shrunk_edge': shrunk_edge,
            'calibrated_edge': calibrated_edge,
            'edge_ci': edge_ci,
            'confidence': confidence,
            'single_available': single_available,
            'recommended_stake_now': stake,
            'strategy_version': 'v5',
        }

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _normalize_market_name(market: str) -> str:
        market = str(market or '1X2')
        if market in ('asian_handicap', 'RSPF'):
            return 'RSPF'
        if market in ('parlay', 'PARLAY'):
            return 'parlay'
        return market

    def _infer_market_probability(self, *, market: str, bet_type: str, odds: float,
                                  book_snapshot: Optional[Dict[str, Any]] = None) -> Tuple[float, str, str]:
        book_snapshot = dict(book_snapshot or {})
        for key in ('market_prob', 'implied_prob', 'selection_implied_prob'):
            value = book_snapshot.get(key)
            try:
                if value is not None:
                    return float(value), key, 'provided'
            except (TypeError, ValueError):
                pass

        odds_map = None
        if isinstance(book_snapshot.get('odds'), dict):
            odds_map = book_snapshot.get('odds')
        elif all(k in book_snapshot for k in ('home', 'draw', 'away')):
            odds_map = {k: book_snapshot.get(k) for k in ('home', 'draw', 'away')}

        if market == '1X2' and odds_map and bet_type in ('home', 'draw', 'away'):
            try:
                implied = self.implied_probabilities({k: float(v) for k, v in odds_map.items()})
                return float(implied[bet_type]), 'odds_map_de_vig', 'de_vigged'
            except (TypeError, ValueError, KeyError):
                pass

        current_odds = book_snapshot.get('current_odds')
        try:
            ref_odds = float(current_odds if current_odds is not None else odds)
            if ref_odds > 1.0:
                return 1.0 / ref_odds, 'single_odds_inverse', 'weak_inverse'
        except (TypeError, ValueError, ZeroDivisionError):
            pass
        return 0.0, 'missing', 'missing'

    @staticmethod
    def _infer_single_available(market: str, book_snapshot: Optional[Dict[str, Any]] = None) -> Optional[bool]:
        snap = dict(book_snapshot or {})
        if market == '1X2' and 'single_spf' in snap:
            return bool(snap.get('single_spf'))
        if market == 'RSPF' and 'single_rqspf' in snap:
            return bool(snap.get('single_rqspf'))
        return None

    def _predict_from_match_name(self, match_name: str) -> Optional[MatchPrediction]:
        if ' vs ' not in match_name:
            return None
        home, away = match_name.split(' vs ', 1)
        home = home.strip()
        away = away.strip()
        if not home or not away:
            return None
        try:
            return self.predictor.predict_match(home, away)
        except Exception:
            return None

    def _confidence(self, edge: float, market: str) -> str:
        """Calibrated confidence level based on edge and market."""
        # Scale thresholds by market difficulty
        scale = self.MARKET_MIN_EDGE.get(market, 0.02) / 0.02

        high_threshold = self.HIGH_EDGE * scale
        medium_threshold = self.MEDIUM_EDGE * scale

        if edge >= high_threshold:
            return 'high'
        elif edge >= medium_threshold:
            return 'medium'
        return 'low'

    @staticmethod
    def _cap_confidence(confidence: str, cap: str) -> str:
        """Return confidence no higher than cap."""
        order = {'low': 0, 'medium': 1, 'high': 2}
        if order.get(confidence, 0) <= order.get(cap, 0):
            return confidence
        return cap

    def _risk_adjusted_confidence(self, base_confidence: str, market_odds: float,
                                  model_p_raw: float, market_imp: float,
                                  edge_ci: Dict) -> Tuple[str, List[str]]:
        """
        Cap confidence for fragile high-edge signals.

        The confidence tier drives Kelly sizing, so it must represent signal
        robustness, not just edge magnitude. High-odds 1X2 longshots can show
        large EV from small model-market probability gaps; keep them visible,
        but do not give them high-confidence sizing until CLV / samples validate
        the calibration.
        """
        adjusted = base_confidence
        notes: List[str] = []
        prob_gap = abs(model_p_raw - market_imp)

        # 3-tier longshot confidence capping (per audit recommendation)
        if market_odds >= self.ULTRA_LONGSHOT_ODDS:
            # Tier 3: 10x+ — extreme longshot, always cap low
            cap = self.ULTRA_LONGSHOT_MAX_CONFIDENCE
            reason = f"ultra-longshot ≥10x cap confidence≤{cap}"
            capped = self._cap_confidence(adjusted, cap)
            if capped != adjusted:
                notes.append(f"{reason}; {adjusted}->{capped}")
                adjusted = capped
        elif market_odds >= self.LONGSHOT_ODDS:
            cap = self.LONGSHOT_MAX_CONFIDENCE
            reason = f"longshot odds cap confidence≤{cap}"
            if prob_gap >= self.MAX_PROB_GAP_HIGH_ODDS:
                cap = self.EXTREME_LONGSHOT_MAX_CONFIDENCE
                reason = (
                    f"longshot + large model-market gap ({prob_gap:.1%}) "
                    f"cap confidence≤{cap}"
                )
            capped = self._cap_confidence(adjusted, cap)
            if capped != adjusted:
                notes.append(f"{reason}; {adjusted}->{capped}")
                adjusted = capped

        if edge_ci and not edge_ci.get('significant', False):
            cap = self.WEAK_CI_MAX_CONFIDENCE
            capped = self._cap_confidence(adjusted, cap)
            if capped != adjusted:
                notes.append(f"weak edge CI cap confidence≤{cap}; {adjusted}->{capped}")
                adjusted = capped

        return adjusted, notes

    def _build_1x2_analysis(self, pred: MatchPrediction, bet_type: str,
                            model_p: float, market_imp: float, edge: float,
                            market_odds: float, fair_odds: float,
                            edge_ci: Dict = None, model_p_raw: float = None,
                            shrinkage: float = 0.0, market: str = '1X2',
                            risk_notes: Optional[List[str]] = None) -> str:
        """Rich analysis text for 1X2 bets."""
        team_name = {
            'home': pred.home,
            'draw': 'Draw',
            'away': pred.away,
            'rspf_home': f'{pred.home} RSPF win',
            'rspf_draw': 'RSPF draw',
            'rspf_away': f'{pred.away} RSPF win',
        }.get(bet_type, bet_type)

        lines = [
            f"Selection: {team_name}",
            f"Market: {market}",
            f"Edge: {edge:+.1%}",
        ]

        # Show shrinkage if applied
        if model_p_raw is not None and shrinkage > 0.01:
            lines.append(f"Model: {model_p:.1%} (raw: {model_p_raw:.1%}, market: {market_imp:.1%}, shrinkage: {shrinkage:.0%})")
        else:
            lines.append(f"Model: {model_p:.1%} vs Market: {market_imp:.1%}")

        # Edge confidence interval
        if edge_ci:
            lines.append(f"Edge CI({edge_ci['ci_level']:.0%}): [{edge_ci['ci_lower']:+.1%}, {edge_ci['ci_upper']:+.1%}] SNR: {edge_ci['snr']:.1f}")
            if not edge_ci['significant']:
                lines.append("WARNING: Edge not statistically significant")
        if risk_notes:
            lines.extend([f"Risk filter: {note}" for note in risk_notes])

        lines.extend([
            f"Fair odds: {1.0/model_p if model_p > 0 else 999:.2f} vs Actual: {market_odds:.2f}",
            f"ELO diff: {pred.elo_diff:+.0f}",
            f"xG: {pred.expected_goals_home:.2f} - {pred.expected_goals_away:.2f}",
        ])

        # Most likely score
        score, prob = pred.most_likely_score()
        lines.append(f"Most likely: {score} ({prob:.1%})")

        # Over/Under hint
        ou_prob = pred.over_under[2.5][0]
        lines.append(f"Over 2.5: {ou_prob:.1%}")

        return '\n'.join(lines)

    def _risk_multiplier(self, pred: MatchPrediction, bet_type: str, market_odds: float,
                         model_p_raw: float, market_imp: float, edge_ci: Dict) -> Tuple[float, List[str]]:
        """Structural risk haircuts for stake sizing.

        v5: Structural variance discounts only (extreme odds, weak CI, ELO mismatch).
        Model-market gap is handled by DecisionEngine.market_regime.
        Odds-band calibration adjustments removed — this is the single place
        where odds-driven stake haircuts live.
        """
        mult = 1.0
        notes: List[str] = []

        if market_odds >= self.ULTRA_LONGSHOT_ODDS:
            # Tier 3: 10x+ — extreme tail risk, Kelly × 0.50
            mult *= self.ULTRA_LONGSHOT_STAKE_MULT
            notes.append(f"ultra-longshot ≥10x; stake x{self.ULTRA_LONGSHOT_STAKE_MULT:.0%}")
        elif market_odds >= self.LONGSHOT_ODDS:
            # Tier 1: 4-10x — longshot variance, Kelly × LONGSHOT_STAKE_MULT
            mult *= self.LONGSHOT_STAKE_MULT
            notes.append(f"longshot odds; stake x{self.LONGSHOT_STAKE_MULT:.0%}")

        if edge_ci and not edge_ci.get('significant', False):
            mult *= self.EDGE_NOT_SIGNIFICANT_STAKE_MULT
            notes.append(
                f"edge CI not significant; stake x{self.EDGE_NOT_SIGNIFICANT_STAKE_MULT:.0%}"
            )

        # Betting against a strong ELO favorite at high odds is where the
        # current Poisson model most often creates fat-tail false positives.
        if (bet_type in ('away', 'rspf_away')
                and pred.elo_diff > self.ELO_LONGSHOT_THRESHOLD
                and market_odds >= self.LONGSHOT_ODDS):
            mult *= self.ELO_LONGSHOT_STAKE_MULT
            notes.append(
                f"away longshot vs strong ELO favorite; stake x{self.ELO_LONGSHOT_STAKE_MULT:.0%}"
            )
        if (bet_type in ('home', 'rspf_home')
                and pred.elo_diff < -self.ELO_LONGSHOT_THRESHOLD
                and market_odds >= self.LONGSHOT_ODDS):
            mult *= self.ELO_LONGSHOT_STAKE_MULT
            notes.append(
                f"home longshot vs strong ELO favorite; stake x{self.ELO_LONGSHOT_STAKE_MULT:.0%}"
            )

        return max(0.0, mult), notes


# ---------------------------------------------------------------------------
# Pick Generator
# ---------------------------------------------------------------------------

class PickGenerator:
    """Generate daily optimal betting picks with risk management."""

    def __init__(self, detector: ValueDetector, bankroll: Bankroll):
        self.detector = detector
        self.bankroll = bankroll
        self.optimizer = PortfolioOptimizer(bankroll)

    def daily_picks(self, date: str,
                    matches_path: str = 'data/matches.json') -> Dict:
        """Generate optimal picks for a specific date."""
        with open(matches_path, 'r', encoding='utf-8') as f:
            data = json.load(f)

        today_matches = [m for m in data['matches'] if m['date'] == date]
        return self.daily_picks_from_matches(date, today_matches)

    def daily_picks_from_matches(self, date: str, today_matches: List[Dict]) -> Dict:
        """Generate optimal picks for already-loaded match dicts."""
        today_matches = [m for m in today_matches if m.get('date') == date]
        all_value_bets: List[ValueBet] = []

        for match in today_matches:
            value_bets = self.detector.analyze_match(match)
            all_value_bets.extend(value_bets)

        # Sort by decision score (not raw edge). Portfolio optimizer uses score.
        all_value_bets.sort(
            key=lambda x: (x.raw_details.get('decision_score', 0.0), x.edge),
            reverse=True,
        )

        daily_limit = self.bankroll.available_daily_exposure(date)
        self.optimizer.max_match_pct = getattr(
            self,
            'MAX_MATCH_EXPOSURE_PCT',
            getattr(self.bankroll, 'MAX_MATCH_EXPOSURE', 0.15),
        )
        portfolio = self.optimizer.optimize(all_value_bets, daily_limit)
        selected_bets = portfolio.selected
        total_stake = portfolio.total_stake

        # --- Non-value matches for context ---
        non_value_matches = []
        for match in today_matches:
            match_name = f"{match['home']} vs {match['away']}"
            has_value = any(b.match == match_name for b in selected_bets)
            if not has_value:
                pred = self.detector.predictor.predict_match(match['home'], match['away'])
                non_value_matches.append({
                    'match': match_name,
                    'odds': match['odds'],
                    'model': {
                        'home': pred.prob_home,
                        'draw': pred.prob_draw,
                        'away': pred.prob_away,
                        'home_raw': pred.raw_prob_home,
                        'draw_raw': pred.raw_prob_draw,
                        'away_raw': pred.raw_prob_away,
                    },
                    'expected_goals': (pred.expected_goals_home, pred.expected_goals_away),
                    'elo_diff': pred.elo_diff,
                    'over_25_prob': pred.over_under[2.5][0],
                    'has_value': False,
                })

        return {
            'date': date,
            'bankroll': self.bankroll.current_capital,
            'picks': selected_bets,
            'total_stake': total_stake,
            'remaining_bankroll': self.bankroll.current_capital - total_stake,
            'daily_limit': daily_limit,
            'pass_matches': non_value_matches,
            'portfolio_rejections': [
                {'match': vb.match, 'bet_type': vb.bet_type, 'reason': reason}
                for vb, reason in portfolio.rejected
            ],
            'portfolio_score': portfolio.total_score,
            'summary': self._summarize(selected_bets, non_value_matches),
        }

    def _summarize(self, picks: List[ValueBet],
                   pass_matches: List[Dict]) -> str:
        """Generate an informative summary of today's analysis."""
        lines = [
            "=" * 65,
            f"  💰 BANKROLL: ¥{self.bankroll.current_capital:.0f}  |  "
            f"PICKS: {len(picks)}  |  PASS: {len(pass_matches)}  |  "
            f"MODE: {self.bankroll.drawdown_mode} | "
            f"PROFILE: {getattr(self.bankroll, 'risk_profile', 'unconfigured')}",
            "=" * 65,
        ]

        if picks:
            lines.append("\n📊 VALUE PICKS:")
            total_edge = 0
            for i, pick in enumerate(picks):
                bet_label = {
                    'home': pick.match.split(' vs ')[0] + ' WIN',
                    'draw': 'DRAW',
                    'away': pick.match.split(' vs ')[1] + ' WIN',
                    'over_2.5': 'OVER 2.5',
                    'under_2.5': 'UNDER 2.5',
                    'btts_yes': 'BTTS YES',
                    'btts_no': 'BTTS NO',
                }.get(pick.bet_type, pick.bet_type.upper())

                conf_emoji = {'high': '🟢', 'medium': '🟡', 'low': '🟠'}[pick.confidence]
                market_tag = '' if pick.market == '1X2' else f' [{pick.market}]'

                lines.append(
                    f"  {i+1}. {conf_emoji} {pick.match} → {bet_label}{market_tag}"
                    f" @ {pick.odds:.2f} | ¥{pick.recommended_stake:.0f} | "
                    f"Edge: {pick.edge:+.1%}"
                )
                total_edge += pick.edge * pick.recommended_stake

            total_stake = sum(p.recommended_stake for p in picks)
            if total_stake > 0:
                weighted_edge = total_edge / total_stake
                lines.append(f"\n  📈 Weighted avg edge: {weighted_edge:+.1%} | "
                             f"Total: ¥{total_stake:.0f}")

        if pass_matches:
            lines.append("\n⏭️  NO VALUE (PASS):")
            for m in pass_matches:
                pred = m['model']
                ou = m.get('over_25_prob', 0)
                lines.append(
                    f"  {m['match']:<28} Model: {pred['home']:.0%}/{pred['draw']:.0%}/{pred['away']:.0%}  "
                    f"O2.5: {ou:.0%}"
                )

        if not picks:
            lines.append("\n⚠️  No value bets found today. Discipline = profit.")

        lines.append("\n" + "=" * 65)
        lines.append(f"  💡 Risk note: {self.bankroll.drawdown_mode} mode | "
                     f"Profile: {getattr(self.bankroll, 'risk_profile', 'unconfigured')} | "
                     f"Max bet: ¥{self.bankroll.max_bet_for_confidence('high'):.0f} | "
                     f"Daily cap: ¥{self.bankroll.daily_exposure_limit():.0f}")
        return '\n'.join(lines)


# ---------------------------------------------------------------------------
# Demo
# ---------------------------------------------------------------------------

def main():
    from predictor import PoissonPredictor

    predictor = PoissonPredictor()
    bankroll = Bankroll(initial_capital=2000)
    detector = ValueDetector(predictor, bankroll, vig_method='shin')

    print("=" * 65)
    print("  VALUE DETECTOR v2 — Multi-Market Analysis")
    print(f"  Vig method: Shin | Bankroll: ¥{bankroll.current_capital:.0f}")
    print("=" * 65)

    # Test on a few matches
    test_matches = [
        {
            'date': '2026-06-12',
            'home': 'Canada',
            'away': 'BosniaHerzegovina',
            'odds': {'home': 1.59, 'draw': 3.38, 'away': 4.90},
        },
        {
            'date': '2026-06-13',
            'home': 'USA',
            'away': 'Paraguay',
            'odds': {'home': 1.87, 'draw': 3.02, 'away': 3.80},
        },
        {
            'date': '2026-06-14',
            'home': 'Germany',
            'away': 'Curacao',
            'odds': {'home': 1.94, 'draw': 4.60, 'away': 2.52},
        },
    ]

    for match in test_matches:
        mkt_imp = detector.implied_probabilities(match['odds'])
        bets = detector.analyze_match(match)

        print(f"\n⚽ {match['home']} vs {match['away']}")
        print(f"   Market implied (Shin): "
              f"H={mkt_imp['home']:.1%} D={mkt_imp['draw']:.1%} A={mkt_imp['away']:.1%}")

        if bets:
            for b in bets:
                print(f"   💰 {b.confidence.upper()} {b.bet_type}: "
                      f"Edge={b.edge:+.1%} Stake=¥{b.recommended_stake:.0f}")
        else:
            print("   ✗ No value found")


if __name__ == '__main__':
    main()
