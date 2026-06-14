"""
Historical Backtesting Framework
=================================
Simulate betting strategies against historical data to validate edge.

Features:
  - Walk-forward backtesting (no look-ahead bias)
  - Multiple strategy variants for comparison
  - Comprehensive metrics: ROI, Sharpe, max drawdown, Calmar ratio
  - Confidence-tier breakdown
  - Equity curve visualization data
  - Synthetic test data generator for validation

Usage:
  python src/backtest.py                    # Run with synthetic data
  python src/backtest.py --data history.json  # Run with real data
"""

import json
import math
import os
import sys
from dataclasses import dataclass, field
from datetime import date as date_cls, timedelta
from typing import List, Dict, Optional, Tuple, Callable
from collections import defaultdict

import numpy as np

# Add src to path for imports
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))
from predictor import PoissonPredictor
from bankroll import Bankroll, Bet
from analyzer import ValueDetector, remove_vig_shin, remove_vig_multiplicative
from risk_profiles import apply_risk_profile
from workspace_config import workspace_default_capital


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------

@dataclass
class BacktestMatch:
    """A single match with known result for backtesting."""
    date: str
    home: str
    away: str
    odds: Dict[str, float]       # {'home': x, 'draw': y, 'away': z}
    result: str                  # 'home', 'draw', 'away'
    score: Optional[Tuple[int, int]] = None
    group: str = ''
    venue: str = ''


@dataclass
class BacktestResult:
    """Complete backtest results."""
    strategy_name: str
    initial_capital: float
    final_capital: float
    total_return: float
    total_bets: int
    win_rate: float
    roi: float                    # Return on investment
    total_profit: float
    sharpe_ratio: float
    sortino_ratio: float
    max_drawdown: float
    max_drawdown_duration: int    # Days at drawdown peak
    calmar_ratio: float           # Total return / max drawdown
    profit_factor: float          # Gross profit / gross loss
    avg_edge: float
    avg_odds: float
    avg_stake: float
    hit_rate_by_confidence: Dict[str, float]
    roi_by_confidence: Dict[str, float]
    equity_curve: List[float]     # Capital after each settled bet
    drawdown_curve: List[float]   # Drawdown after each settled bet
    monthly_returns: Dict[str, float]
    best_bet: Optional[Bet] = None
    worst_bet: Optional[Bet] = None
    bet_history: List[Bet] = field(default_factory=list)


@dataclass
class BankrollReplayReport:
    """Analytics view over settled bankroll tickets without fabricating match results."""
    bankroll_path: str
    initial_capital: float
    current_capital: float
    total_history: int
    settled_bets: int
    pending_bets: int
    wins: int
    losses: int
    pushes: int
    half_wins: int
    half_losses: int
    total_staked: float
    pending_exposure: float
    total_profit: float
    bankroll_return: float
    realized_roi: float
    avg_edge: float
    avg_odds: float
    expected_profit_at_ticket: float
    reviewed_tickets: int
    decision_scored_tickets: int
    avg_clv: Optional[float]
    avg_decision_score: Optional[float]
    avg_current_recommended_stake: Optional[float]
    grade_breakdown: Dict[str, int]
    regime_breakdown: Dict[str, int]
    by_market: Dict[str, Dict[str, float]]
    by_confidence: Dict[str, Dict[str, float]]
    best_bet: Optional[Bet] = None
    worst_bet: Optional[Bet] = None


# ---------------------------------------------------------------------------
# Backtest Engine
# ---------------------------------------------------------------------------

class BacktestEngine:
    """
    Walk-forward backtesting engine.

    Simulates realistic betting: at each date, only past data is available.
    The model can optionally update ELOs as results come in.
    """

    def __init__(self, predictor: PoissonPredictor = None,
                 initial_capital: float = 1000.0,
                 vig_method: str = 'shin',
                 update_elo: bool = True,
                 elo_k_factor: float = 20.0,
                 risk_profile: Optional[str] = None):
        self.predictor = predictor or PoissonPredictor()
        self.initial_capital = initial_capital
        self.vig_method = vig_method
        self.update_elo = update_elo
        self.elo_k_factor = elo_k_factor
        self.risk_profile = risk_profile

    def run(self, matches: List[BacktestMatch],
            strategy: str = 'kelly') -> BacktestResult:
        """
        Run backtest on historical matches.

        Args:
            matches: List of matches with known results, sorted by date
            strategy: 'kelly', 'flat', 'fractional'

        Returns:
            BacktestResult with full metrics
        """
        # Use a unique fresh temp save path to avoid loading stale state from
        # previous backtests or touching the real bankroll.
        import tempfile, os, uuid
        tmp_path = os.path.join(tempfile.gettempdir(), f'backtest_bankroll_{uuid.uuid4().hex}.json')
        with open(tmp_path, 'w', encoding='utf-8') as f:
            json.dump({
                'initial_capital': self.initial_capital,
                'current_capital': self.initial_capital,
                'history': [],
            }, f)
        bankroll = Bankroll(initial_capital=self.initial_capital, save_path=tmp_path)
        detector = ValueDetector(self.predictor, bankroll, vig_method=self.vig_method)
        apply_risk_profile(bankroll, detector, requested_name=self.risk_profile)

        all_bets: List[Bet] = []
        equity = [self.initial_capital]
        daily_pnl: Dict[str, float] = defaultdict(float)

        for match in matches:
            # --- Generate prediction using current (walk-forward) state ---
            pred = self.predictor.predict_match(match.home, match.away)
            implied = self._remove_vig(match.odds)

            # --- Check each outcome for value ---
            outcomes = [
                ('home', pred.prob_home, match.odds['home'], implied['home']),
                ('draw', pred.prob_draw, match.odds['draw'], implied['draw']),
                ('away', pred.prob_away, match.odds['away'], implied['away']),
            ]

            for bet_type, model_p, mkt_odds, mkt_imp in outcomes:
                edge = model_p * mkt_odds - 1.0

                if edge < 0.02:  # Minimum edge
                    continue

                confidence = self._confidence(edge)
                stake, _, analysis = bankroll.recommended_stake(
                    model_p, mkt_odds, confidence)

                if strategy == 'flat':
                    stake = min(self.initial_capital * 0.02, bankroll.max_bet_for_confidence(confidence))
                elif strategy in ('quarter_kelly', 'fractional'):
                    # Bankroll.recommended_stake already applies adaptive fractional
                    # Kelly.  This variant is intentionally more conservative.
                    stake *= 0.50
                elif strategy != 'kelly':
                    raise ValueError(f"Unknown strategy: {strategy}")

                if stake <= 0:
                    continue

                # --- Place bet ---
                bet = bankroll.place_bet(
                    date=match.date,
                    match=f"{match.home} vs {match.away}",
                    bet_type=bet_type,
                    odds=mkt_odds,
                    model_prob=model_p,
                    stake=stake,
                    confidence=confidence,
                    market='1X2',
                )

                # --- Determine result ---
                if bet_type == match.result:
                    result = 'win'
                elif bet_type == 'draw' and match.result == 'draw':
                    result = 'win'
                else:
                    result = 'loss'

                # --- Settle ---
                bankroll.settle_bet(bet, result)
                all_bets.append(bet)
                equity.append(bankroll.current_capital)
                daily_pnl[match.date] += bet.profit or 0

            # --- Update ELO after match result is known ---
            if self.update_elo:
                self.predictor.update_elo(
                    match.home, match.away, match.result,
                    neutral_venue=True, k_factor=self.elo_k_factor,
                )

        # --- Compute metrics ---
        return self._compute_metrics(
            strategy, all_bets, equity, daily_pnl, bankroll)

    def compare_strategies(self, matches: List[BacktestMatch],
                           strategies: List[str] = None) -> Dict[str, BacktestResult]:
        """Run multiple strategies and compare results."""
        if strategies is None:
            strategies = ['kelly', 'flat', 'quarter_kelly']

        results = {}
        for strat in strategies:
            # Reset predictor for each strategy run
            self.predictor = PoissonPredictor()
            results[strat] = self.run(matches, strategy=strat)

        return results

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _remove_vig(self, odds: Dict[str, float]) -> Dict[str, float]:
        if self.vig_method == 'shin':
            return remove_vig_shin(odds)
        return remove_vig_multiplicative(odds)

    def _confidence(self, edge: float) -> str:
        if edge >= 0.10:
            return 'high'
        elif edge >= 0.05:
            return 'medium'
        return 'low'

    def _compute_metrics(self, strategy: str, bets: List[Bet],
                         equity: List[float], daily_pnl: Dict[str, float],
                         bankroll: Bankroll) -> BacktestResult:
        """Compute comprehensive performance metrics."""
        settled = [b for b in bets if b.result is not None]
        if not settled:
            return BacktestResult(
                strategy_name=strategy,
                initial_capital=self.initial_capital,
                final_capital=self.initial_capital,
                total_return=0, total_bets=0, win_rate=0, roi=0,
                total_profit=0, sharpe_ratio=0, sortino_ratio=0,
                max_drawdown=0, max_drawdown_duration=0, calmar_ratio=0,
                profit_factor=0, avg_edge=0, avg_odds=0, avg_stake=0,
                hit_rate_by_confidence={}, roi_by_confidence={},
                equity_curve=equity, drawdown_curve=[0],
                monthly_returns={},
            )

        wins = sum(1 for b in settled if b.result == 'win')
        total_staked = sum(b.stake for b in settled)
        total_profit = sum(b.profit for b in settled if b.profit is not None)
        gross_profit = sum(b.profit for b in settled
                          if b.profit is not None and b.profit > 0)
        gross_loss = abs(sum(b.profit for b in settled
                            if b.profit is not None and b.profit < 0)) or 0.01

        dd_curve = []
        peak = equity[0]
        max_dd = 0.0
        dd_start = 0
        max_dd_duration = 0
        in_dd = False

        for i, val in enumerate(equity):
            if val > peak:
                peak = val
                if in_dd:
                    max_dd_duration = max(max_dd_duration, i - dd_start)
                    in_dd = False
            dd = (peak - val) / peak if peak > 0 else 0
            if dd > 0 and not in_dd:
                dd_start = i
                in_dd = True
            dd_curve.append(dd)
            if dd > max_dd:
                max_dd = dd

        if in_dd:
            max_dd_duration = max(max_dd_duration, len(equity) - dd_start)

        returns = []
        for i in range(1, len(equity)):
            if equity[i-1] > 0:
                ret = (equity[i] - equity[i-1]) / equity[i-1]
                returns.append(ret)

        if len(returns) >= 3:
            mean_ret = np.mean(returns)
            std_ret = np.std(returns, ddof=1) if len(returns) > 1 else 0.01
            sharpe = (mean_ret / std_ret) * math.sqrt(len(settled)) if std_ret > 0 else 0
            downside = [r for r in returns if r < 0]
            if downside:
                downside_std = np.std(downside, ddof=1) if len(downside) > 1 else 0.01
                sortino = (mean_ret / downside_std) * math.sqrt(len(settled)) if downside_std > 0 else 0
            else:
                sortino = float('inf')
        else:
            sharpe = 0.0
            sortino = 0.0

        calmar = (equity[-1] / equity[0] - 1) / max_dd if max_dd > 0 else float('inf')

        by_conf_hit = {}
        by_conf_roi = {}
        for conf in ('high', 'medium', 'low'):
            conf_bets = [b for b in settled if b.confidence == conf]
            if conf_bets:
                conf_wins = sum(1 for b in conf_bets if b.result == 'win')
                conf_staked = sum(b.stake for b in conf_bets)
                conf_profit = sum(b.profit for b in conf_bets if b.profit is not None)
                by_conf_hit[conf] = conf_wins / len(conf_bets)
                by_conf_roi[conf] = conf_profit / conf_staked if conf_staked > 0 else 0
            else:
                by_conf_hit[conf] = 0.0
                by_conf_roi[conf] = 0.0

        monthly: Dict[str, float] = defaultdict(float)
        for b in settled:
            if b.date and b.profit is not None:
                month_key = b.date[:7]
                monthly[month_key] += b.profit

        return BacktestResult(
            strategy_name=strategy,
            initial_capital=self.initial_capital,
            final_capital=bankroll.current_capital,
            total_return=(bankroll.current_capital - self.initial_capital) / self.initial_capital,
            total_bets=len(settled),
            win_rate=wins / len(settled) if settled else 0,
            roi=total_profit / total_staked if total_staked > 0 else 0,
            total_profit=total_profit,
            sharpe_ratio=sharpe,
            sortino_ratio=sortino,
            max_drawdown=max_dd,
            max_drawdown_duration=max_dd_duration,
            calmar_ratio=calmar,
            profit_factor=gross_profit / gross_loss,
            avg_edge=sum(b.edge for b in settled) / len(settled),
            avg_odds=sum(b.odds for b in settled) / len(settled),
            avg_stake=sum(b.stake for b in settled) / len(settled),
            hit_rate_by_confidence=by_conf_hit,
            roi_by_confidence=by_conf_roi,
            equity_curve=equity,
            drawdown_curve=dd_curve,
            monthly_returns=dict(monthly),
            best_bet=max(settled, key=lambda b: b.profit or -9999, default=None),
            worst_bet=min(settled, key=lambda b: b.profit or 9999, default=None),
            bet_history=settled,
        )


def load_backtest_matches(data_path: str) -> List[BacktestMatch]:
    """
    Load real match results for walk-forward backtesting.

    Accepted shape:
      {"matches": [{date, home, away, odds, result, ...}]}

    result supports:
      - "home" / "draw" / "away"
      - {"score_home": 1, "score_away": 0}
    """
    with open(data_path, 'r', encoding='utf-8') as f:
        data = json.load(f)

    raw_matches = data.get('matches', data if isinstance(data, list) else [])
    if not isinstance(raw_matches, list):
        raise ValueError(f"Unsupported backtest data format: {data_path}")

    out: List[BacktestMatch] = []
    for item in raw_matches:
        if not isinstance(item, dict):
            continue
        odds = item.get('odds')
        if not isinstance(odds, dict) or not all(k in odds for k in ('home', 'draw', 'away')):
            continue

        result_field = item.get('result')
        score: Optional[Tuple[int, int]] = None
        result: Optional[str] = None

        if isinstance(result_field, str):
            result = result_field.strip().lower()
            if result not in ('home', 'draw', 'away'):
                result = None
        elif isinstance(result_field, dict):
            try:
                score_home = int(result_field['score_home'])
                score_away = int(result_field['score_away'])
                score = (score_home, score_away)
                result = 'home' if score_home > score_away else 'away' if score_away > score_home else 'draw'
            except (KeyError, TypeError, ValueError):
                result = None

        if result is None:
            continue

        if score is None and 'score_home' in item and 'score_away' in item:
            try:
                score = (int(item['score_home']), int(item['score_away']))
            except (TypeError, ValueError):
                score = None

        out.append(BacktestMatch(
            date=str(item.get('date', '')),
            home=str(item.get('home', '')),
            away=str(item.get('away', '')),
            odds={
                'home': float(odds['home']),
                'draw': float(odds['draw']),
                'away': float(odds['away']),
            },
            result=result,
            score=score,
            group=str(item.get('group', '')),
            venue=str(item.get('venue', '')),
        ))

    out = [m for m in out if m.date and m.home and m.away]
    out.sort(key=lambda m: m.date)
    if not out:
        raise ValueError(f"No settled matches with odds found in {data_path}")
    return out


def load_bankroll_settled_bets_as_backtest_matches(bankroll_path: str) -> List[BacktestMatch]:
    """
    Convert settled tickets in bankroll.json into a replayable backtest dataset.

    Limitations:
      - only supports settled 1X2 singles as synthetic historical rows
      - result is inferred from settled ticket outcome and selected side
    """
    with open(bankroll_path, 'r', encoding='utf-8') as f:
        data = json.load(f)

    out: List[BacktestMatch] = []
    for item in data.get('history', []):
        if not isinstance(item, dict):
            continue
        if item.get('market') != '1X2':
            continue
        if item.get('result') not in ('win', 'loss', 'push'):
            continue

        match = str(item.get('match', ''))
        if ' vs ' not in match:
            continue
        home, away = match.split(' vs ', 1)
        bet_type = str(item.get('bet_type', ''))
        odds_value = float(item.get('odds', 0) or 0)
        if odds_value <= 1.0:
            continue

        if item['result'] == 'push' and bet_type == 'draw':
            match_result = 'draw'
        elif item['result'] == 'win':
            if bet_type not in ('home', 'draw', 'away'):
                continue
            match_result = bet_type
        elif item['result'] == 'loss':
            # Loss only gives partial information. Skip because true result is ambiguous.
            continue
        else:
            continue

        neutral_odds = {'home': 3.0, 'draw': 3.0, 'away': 3.0}
        neutral_odds[bet_type] = odds_value

        out.append(BacktestMatch(
            date=str(item.get('date', '')),
            home=home.strip(),
            away=away.strip(),
            odds=neutral_odds,
            result=match_result,
            score=None,
            group='BANKROLL',
        ))

    out = [m for m in out if m.date and m.home and m.away]
    out.sort(key=lambda m: m.date)
    if not out:
        raise ValueError(f"No replayable settled 1X2 bankroll bets found in {bankroll_path}")
    return out


def load_bankroll_replay_report(bankroll_path: str) -> BankrollReplayReport:
    """
    Build a settled-ticket analytics report from bankroll.json.

    Unlike walk-forward match backtesting, this report does not fabricate
    missing historical market data or infer the true result from losing slips.
    It works on any mixture of wins/losses/pushes and preserves real ticket
    metadata such as CLV/review snapshots.
    """
    if not os.path.exists(bankroll_path):
        raise FileNotFoundError(bankroll_path)

    bankroll = Bankroll(initial_capital=1000.0, save_path=bankroll_path)
    history = bankroll.history
    settled = [b for b in history if b.result is not None]
    pending = [b for b in history if b.result is None]

    wins = [b for b in settled if b.result == 'win']
    losses = [b for b in settled if b.result == 'loss']
    pushes = [b for b in settled if b.result == 'push']
    half_wins = [b for b in settled if b.result == 'half_win']
    half_losses = [b for b in settled if b.result == 'half_loss']

    total_staked = sum(b.stake for b in settled)
    pending_exposure = sum(b.stake for b in pending)
    total_profit = sum(b.profit or 0.0 for b in settled)
    bankroll_return = (
        (bankroll.current_capital - bankroll.initial_capital) / bankroll.initial_capital
        if bankroll.initial_capital > 0 else 0.0
    )
    realized_roi = total_profit / total_staked if total_staked > 0 else 0.0
    avg_edge = sum(b.edge for b in settled) / len(settled) if settled else 0.0
    avg_odds = sum(b.odds for b in settled) / len(settled) if settled else 0.0
    expected_profit = sum((b.edge or 0.0) * b.stake for b in settled)

    reviewed = [b for b in history if isinstance(b.review_snapshot, dict) and b.review_snapshot]
    clv_values = [
        float(b.review_snapshot['clv'])
        for b in reviewed
        if b.review_snapshot.get('clv') is not None
    ]
    recommended_stakes = [
        float(b.review_snapshot['recommended_stake_raw'])
        for b in reviewed
        if b.review_snapshot.get('recommended_stake_raw') is not None
    ]
    decision_scored = [b for b in history if isinstance(getattr(b, 'decision_snapshot', {}), dict) and b.decision_snapshot]
    decision_scores = [
        float(b.decision_snapshot['score'])
        for b in decision_scored
        if b.decision_snapshot.get('score') is not None
    ]
    grade_breakdown: Dict[str, int] = defaultdict(int)
    regime_breakdown: Dict[str, int] = defaultdict(int)
    for b in decision_scored:
        grade = str(b.decision_snapshot.get('grade', '')).strip().upper()
        if grade:
            grade_breakdown[grade] += 1
        regime = str(b.decision_snapshot.get('market_regime', '')).strip().lower()
        if regime:
            regime_breakdown[regime] += 1

    def summarize_groups(items: List[Bet], key_fn: Callable[[Bet], str]) -> Dict[str, Dict[str, float]]:
        buckets: Dict[str, List[Bet]] = defaultdict(list)
        for bet in items:
            buckets[key_fn(bet)].append(bet)

        out: Dict[str, Dict[str, float]] = {}
        for key, bets in buckets.items():
            bucket_stake = sum(b.stake for b in bets)
            bucket_profit = sum(b.profit or 0.0 for b in bets)
            out[key] = {
                'bets': len(bets),
                'wins': sum(1 for b in bets if b.result == 'win'),
                'roi': bucket_profit / bucket_stake if bucket_stake > 0 else 0.0,
                'profit': bucket_profit,
                'avg_edge': sum(b.edge for b in bets) / len(bets) if bets else 0.0,
            }
        return dict(sorted(out.items(), key=lambda item: item[0]))

    return BankrollReplayReport(
        bankroll_path=os.path.abspath(bankroll_path),
        initial_capital=bankroll.initial_capital,
        current_capital=bankroll.current_capital,
        total_history=len(history),
        settled_bets=len(settled),
        pending_bets=len(pending),
        wins=len(wins),
        losses=len(losses),
        pushes=len(pushes),
        half_wins=len(half_wins),
        half_losses=len(half_losses),
        total_staked=total_staked,
        pending_exposure=pending_exposure,
        total_profit=total_profit,
        bankroll_return=bankroll_return,
        realized_roi=realized_roi,
        avg_edge=avg_edge,
        avg_odds=avg_odds,
        expected_profit_at_ticket=expected_profit,
        reviewed_tickets=len(reviewed),
        decision_scored_tickets=len(decision_scored),
        avg_clv=(sum(clv_values) / len(clv_values)) if clv_values else None,
        avg_decision_score=(sum(decision_scores) / len(decision_scores)) if decision_scores else None,
        avg_current_recommended_stake=(
            sum(recommended_stakes) / len(recommended_stakes)
            if recommended_stakes else None
        ),
        grade_breakdown=dict(sorted(grade_breakdown.items())),
        regime_breakdown=dict(sorted(regime_breakdown.items())),
        by_market=summarize_groups(settled, lambda b: b.market),
        by_confidence=summarize_groups(settled, lambda b: b.confidence),
        best_bet=max(settled, key=lambda b: b.profit or -9999, default=None),
        worst_bet=min(settled, key=lambda b: b.profit or 9999, default=None),
    )


# ---------------------------------------------------------------------------
# Synthetic data generator (for testing without real historical data)
# ---------------------------------------------------------------------------

def generate_synthetic_matches(
    n_matches: int = 100,
    teams_pool: List[str] = None,
    seed: int = 42,
    model_accuracy: float = 0.55,  # How often model is "right" (creates value)
) -> List[BacktestMatch]:
    """
    Generate synthetic match data for backtesting.

    This creates realistic-looking data where the model has a known edge,
    useful for validating the backtesting framework itself.
    """
    rng = np.random.default_rng(seed)

    if teams_pool is None:
        # Use teams from actual World Cup 2026 data
        import json
        try:
            with open('data/teams.json', 'r', encoding='utf-8') as f:
                teams_data = json.load(f)
            teams_pool = list(teams_data['teams'].keys())
            elos = {t: info['elo'] for t, info in teams_data['teams'].items()}
        except (FileNotFoundError, KeyError):
            teams_pool = [
                'Argentina', 'Brazil', 'England', 'France', 'Germany',
                'Spain', 'Portugal', 'Netherlands', 'Belgium',
                'Croatia', 'Uruguay', 'Mexico', 'USA', 'Morocco',
                'Japan', 'Senegal', 'Switzerland', 'Colombia', 'Sweden',
            ]
            elos = {team: rng.integers(1500, 2000) for team in teams_pool}
    else:
        elos = {team: rng.integers(1500, 2000) for team in teams_pool}

    matches = []
    start_date = '2026-01-01'

    for i in range(n_matches):
        # Pick two teams
        home, away = rng.choice(teams_pool, size=2, replace=False)

        elo_diff = elos[home] - elos[away] + 100  # home advantage

        # True probabilities
        true_home = 1.0 / (1.0 + math.exp(-elo_diff / 400.0))
        true_home = 0.05 + 0.90 * true_home  # clamp
        true_draw = 0.28 * (1.0 - (2.0 * abs(true_home - 0.5)) ** 1.3)
        true_home = max(0.05, true_home - true_draw / 2)
        true_draw = max(0.05, min(0.35, true_draw))
        true_away = 1.0 - true_home - true_draw
        true_away = max(0.05, true_away)
        total = true_home + true_draw + true_away
        true_home, true_draw, true_away = true_home / total, true_draw / total, true_away / total

        # Market odds (with vig)
        vig = 1.06  # 6% overround
        raw_odds = {
            'home': 1.0 / (true_home * vig),
            'draw': 1.0 / (true_draw * vig),
            'away': 1.0 / (true_away * vig),
        }
        # Round to realistic odds
        odds = {k: round(max(1.05, v) * 20) / 20 for k, v in raw_odds.items()}

        # Generate result
        r = rng.random()
        if r < true_home:
            result = 'home'
        elif r < true_home + true_draw:
            result = 'draw'
        else:
            result = 'away'

        # Score
        goals_home = rng.poisson(1.4)
        goals_away = rng.poisson(1.2)
        if result == 'home' and goals_home <= goals_away:
            goals_home = goals_away + rng.integers(1, 3)
        elif result == 'away' and goals_away <= goals_home:
            goals_away = goals_home + rng.integers(1, 3)
        elif result == 'draw' and goals_home != goals_away:
            m = max(goals_home, goals_away)
            goals_home = m
            goals_away = m

        day_offset = i * 3  # match every 3 days
        date = (date_cls(2026, 1, 1) + timedelta(days=day_offset)).isoformat()

        matches.append(BacktestMatch(
            date=date,
            home=home,
            away=away,
            odds=odds,
            result=result,
            score=(goals_home, goals_away),
            group='TEST',
        ))

    return sorted(matches, key=lambda m: m.date)


# ---------------------------------------------------------------------------
# Report formatting
# ---------------------------------------------------------------------------

def format_backtest_report(result: BacktestResult) -> str:
    """Generate a comprehensive backtest report."""
    lines = [
        "=" * 70,
        f"  BACKTEST RESULTS — {result.strategy_name.upper()}",
        "=" * 70,
        "",
        "  PERFORMANCE SUMMARY",
        "  " + "-" * 50,
        f"  Initial Capital:      ¥{result.initial_capital:>12,.0f}",
        f"  Final Capital:        ¥{result.final_capital:>12,.0f}",
        f"  Total Return:         {result.total_return:>13.1%}",
        f"  Total Profit:         ¥{result.total_profit:>12,.0f}",
        f"  Total Bets:           {result.total_bets:>13}",
        f"  Win Rate:             {result.win_rate:>13.1%}",
        f"  ROI (on turnover):    {result.roi:>13.1%}",
        "",
        "  RISK METRICS",
        "  " + "-" * 50,
        f"  Sharpe Ratio:         {result.sharpe_ratio:>13.3f}",
        f"  Sortino Ratio:        {result.sortino_ratio:>13.3f}",
        f"  Max Drawdown:         {result.max_drawdown:>13.1%}",
        f"  Max DD Duration:      {result.max_drawdown_duration:>10} bets",
        f"  Calmar Ratio:         {result.calmar_ratio:>13.2f}",
        f"  Profit Factor:        {result.profit_factor:>13.2f}",
        "",
        "  BET CHARACTERISTICS",
        "  " + "-" * 50,
        f"  Avg Edge:             {result.avg_edge:>13.1%}",
        f"  Avg Odds:             {result.avg_odds:>13.2f}",
        f"  Avg Stake:            ¥{result.avg_stake:>12,.0f}",
        "",
        "  BY CONFIDENCE TIER",
        "  " + "-" * 50,
    ]

    for conf in ('high', 'medium', 'low'):
        hr = result.hit_rate_by_confidence.get(conf, 0)
        roi = result.roi_by_confidence.get(conf, 0)
        lines.append(f"  {conf.upper():<8}           Hit: {hr:>6.1%}  ROI: {roi:>7.1%}")

    if result.best_bet:
        lines += [
            "",
            f"  Best Bet:  {result.best_bet.match} → {result.best_bet.bet_type}"
            f" @ {result.best_bet.odds:.2f} (¥{result.best_bet.profit:+.0f})",
        ]
    if result.worst_bet:
        lines += [
            f"  Worst Bet: {result.worst_bet.match} → {result.worst_bet.bet_type}"
            f" @ {result.worst_bet.odds:.2f} (¥{result.worst_bet.profit:+.0f})",
        ]

    lines += ["", "=" * 70]
    return '\n'.join(lines)


def format_bankroll_replay_report(report: BankrollReplayReport) -> str:
    """Render a settled-ticket analytics report from bankroll history."""
    avg_clv_str = f"{report.avg_clv:+.1%}" if report.avg_clv is not None else "--"
    avg_decision_str = f"{report.avg_decision_score:.3f}" if report.avg_decision_score is not None else "--"
    avg_repriced_stake_str = (
        f"¥{report.avg_current_recommended_stake:,.0f}"
        if report.avg_current_recommended_stake is not None else "--"
    )
    lines = [
        "=" * 70,
        "  BANKROLL REPLAY REPORT",
        "=" * 70,
        "",
        f"  Source:               {report.bankroll_path}",
        "",
        "  CAPITAL & TICKETS",
        "  " + "-" * 50,
        f"  Initial Capital:      ¥{report.initial_capital:>12,.0f}",
        f"  Current Capital:      ¥{report.current_capital:>12,.0f}",
        f"  Bankroll Return:      {report.bankroll_return:>13.1%}",
        f"  History Records:      {report.total_history:>13}",
        f"  Settled Tickets:      {report.settled_bets:>13}",
        f"  Pending Tickets:      {report.pending_bets:>13}",
        f"  Pending Exposure:     ¥{report.pending_exposure:>12,.0f}",
        "",
        "  REALIZED PERFORMANCE",
        "  " + "-" * 50,
        f"  Total Staked:         ¥{report.total_staked:>12,.0f}",
        f"  Total Profit:         ¥{report.total_profit:>12,.0f}",
        f"  ROI (settled):        {report.realized_roi:>13.1%}",
        f"  Record W/L/P:         {report.wins}/{report.losses}/{report.pushes}"
        f"  (+{report.half_wins} HW / +{report.half_losses} HL)",
        f"  Avg Ticket Edge:      {report.avg_edge:>13.1%}",
        f"  Avg Odds:             {report.avg_odds:>13.2f}",
        f"  Expected Profit@bet:  ¥{report.expected_profit_at_ticket:>12,.0f}",
        "",
        "  REVIEW / CLV COVERAGE",
        "  " + "-" * 50,
        f"  Reviewed Tickets:     {report.reviewed_tickets:>13}",
        f"  Decision Scored:      {report.decision_scored_tickets:>13}",
        f"  Avg CLV:              {avg_clv_str:>13}",
        f"  Avg Decision Score:   {avg_decision_str:>13}",
        f"  Avg Repriced Stake:   {avg_repriced_stake_str:>13}",
    ]

    if report.grade_breakdown:
        grade_str = "  ".join(f"{k}:{v}" for k, v in report.grade_breakdown.items())
        lines.append(f"  Grade Breakdown:      {grade_str}")
    if report.regime_breakdown:
        regime_str = "  ".join(f"{k}:{v}" for k, v in report.regime_breakdown.items())
        lines.append(f"  Regime Breakdown:     {regime_str}")

    if report.by_market:
        lines += ["", "  BY MARKET", "  " + "-" * 50]
        for market, stats in report.by_market.items():
            lines.append(
                f"  {market:<18} bets={int(stats['bets']):>3}  "
                f"roi={stats['roi']:+7.1%}  pnl=¥{stats['profit']:+7.0f}  "
                f"edge={stats['avg_edge']:+6.1%}"
            )

    if report.by_confidence:
        lines += ["", "  BY CONFIDENCE", "  " + "-" * 50]
        for conf, stats in report.by_confidence.items():
            lines.append(
                f"  {conf:<18} bets={int(stats['bets']):>3}  "
                f"wins={int(stats['wins']):>3}  roi={stats['roi']:+7.1%}  "
                f"pnl=¥{stats['profit']:+7.0f}"
            )

    if report.best_bet:
        lines += [
            "",
            f"  Best Ticket:  {report.best_bet.match} → {report.best_bet.bet_type}"
            f" @ {report.best_bet.odds:.2f} (¥{report.best_bet.profit:+.0f})",
        ]
    if report.worst_bet:
        lines += [
            f"  Worst Ticket: {report.worst_bet.match} → {report.worst_bet.bet_type}"
            f" @ {report.worst_bet.odds:.2f} (¥{report.worst_bet.profit:+.0f})",
        ]

    lines += [
        "",
        "  NOTE",
        "  " + "-" * 50,
        "  This is ticket-level replay analytics, not a synthetic match-result backtest.",
        "=" * 70,
    ]
    return '\n'.join(lines)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    """Run backtest on synthetic data to validate the framework."""
    import argparse

    parser = argparse.ArgumentParser(description='Backtest betting strategies')
    parser.add_argument('--data', type=str, help='Path to historical matches JSON')
    parser.add_argument('--n', type=int, default=200, help='Number of synthetic matches')
    parser.add_argument('--capital', type=float, default=1000, help='Initial capital')
    parser.add_argument('--strategies', nargs='+', default=['kelly'],
                        help='Strategies to test')
    parser.add_argument('--seed', type=int, default=42, help='Random seed')
    args = parser.parse_args()

    print("=" * 70)
    print("  WORLD CUP 2026 — BACKTESTING FRAMEWORK")
    print("=" * 70)

    # Generate or load data
    if args.data and os.path.exists(args.data):
        print(f"\nLoading historical data from {args.data}...")
        # TODO: implement real data loading
        print("(Real data loading not yet implemented, using synthetic)")
        matches = generate_synthetic_matches(n_matches=args.n, seed=args.seed)
    else:
        print(f"\nGenerating {args.n} synthetic matches (seed={args.seed})...")
        matches = generate_synthetic_matches(n_matches=args.n, seed=args.seed)

    print(f"Loaded {len(matches)} matches from {matches[0].date} to {matches[-1].date}")

    # Run backtest
    engine = BacktestEngine(initial_capital=args.capital)
    results = engine.compare_strategies(matches, strategies=args.strategies)

    for name, result in results.items():
        print()
        print(format_backtest_report(result))

    # Strategy comparison
    if len(results) > 1:
        print("\n" + "=" * 70)
        print("  STRATEGY COMPARISON")
        print("=" * 70)
        print(f"{'Strategy':<20} {'Return':>8} {'Sharpe':>8} {'MaxDD':>8} {'WinRate':>8} {'Bets':>6}")
        print("-" * 62)
        for name, r in results.items():
            print(f"{name:<20} {r.total_return:>7.1%} {r.sharpe_ratio:>8.3f} "
                  f"{r.max_drawdown:>7.1%} {r.win_rate:>7.1%} {r.total_bets:>6}")


if __name__ == '__main__':
    main()
