"""
Bankroll Management v2 — Adaptive Kelly Criterion + Drawdown Control
=====================================================================

Key improvements over v1:
  - Adaptive Kelly fraction: larger edge → larger fraction (capped)
  - Drawdown protection: reduce stakes when in a losing streak
  - Confidence-tiered limits: different max bet by confidence level
  - Dynamic exposure limits: tighter on drawdown
  - Risk-of-ruin monitoring
  - Sharpe-like efficiency tracking
"""

import json
import os
import math
from dataclasses import dataclass, field
from typing import List, Optional, Dict, Tuple, Any
from datetime import datetime


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------

@dataclass
class Bet:
    """A single bet record."""
    date: str
    match: str
    bet_type: str           # 'home', 'draw', 'away', 'parlay_2x1', etc.
    odds: float
    stake: float
    model_prob: float
    kelly_fraction: float
    edge: float = 0.0
    confidence: str = 'low'         # 'high', 'medium', 'low'
    market: str = '1X2'             # '1X2', 'over_under', 'btts', 'asian_handicap', 'parlay'
    result: Optional[str] = None
    profit: Optional[float] = None
    bet_id: str = ''                # stable local id for settlement/review
    placed_at: str = ''             # ISO timestamp when recorded
    settled_at: Optional[str] = None
    notes: str = ''
    legs: List[Dict[str, Any]] = field(default_factory=list)
    book_snapshot: Dict[str, Any] = field(default_factory=dict)
    review_snapshot: Dict[str, Any] = field(default_factory=dict)
    decision_snapshot: Dict[str, Any] = field(default_factory=dict)
    source_snapshot_hash: str = ''
    strategy_version: str = 'v4'


@dataclass
class BankrollStats:
    """Detailed statistics container."""
    initial_capital: float
    current_capital: float
    growth: float
    total_profit: float
    roi: float
    total_bets: int
    pending: int
    wins: int
    losses: int
    pushes: int
    half_wins: int
    half_losses: int
    win_rate: float
    total_staked: float
    pending_stake: float
    total_exposure: float
    available_for_daily: float
    peak_capital: float
    current_drawdown: float          # % from peak
    max_drawdown: float              # worst drawdown ever
    sharpe_ratio: float              # simplified Sharpe
    profit_factor: float             # gross profit / gross loss
    avg_edge: float                  # average edge taken
    avg_odds: float
    by_confidence: Dict[str, dict]   # stats per confidence tier
    equity_curve: List[float]        # capital after each bet


# ---------------------------------------------------------------------------
# Bankroll Manager
# ---------------------------------------------------------------------------

class Bankroll:
    """Manages betting bankroll with adaptive Kelly criterion."""

    # --- Risk Parameters ---

    # Adaptive Kelly: edge → Kelly fraction mapping
    KELLY_BASE = 0.15                # Base Kelly fraction (conservative)
    KELLY_MAX = 0.40                 # Max Kelly fraction for strongest signals
    KELLY_EDGE_SCALE = 0.08          # Edge at which Kelly reaches midpoint

    # --- Kelly Uncertainty Discount ---
    UNCERTAINTY_N_EFF = 128          # Effective sample size
    UNCERTAINTY_MIN_DISCOUNT = 0.25  # Never discount below 25% of original Kelly

    # Bet size limits
    MAX_BET_PCT_HIGH = 0.15          # Max 15% for high-confidence bets
    MAX_BET_PCT_MEDIUM = 0.10        # Max 10% for medium
    MAX_BET_PCT_LOW = 0.05           # Max 5% for low
    MAX_ABSOLUTE_BET = 300.0         # Hard cap (fallback; overridden by dynamic calc)
    MAX_ABSOLUTE_BET_PCT = 0.07      # Dynamic cap: 7% of bankroll (¥350@¥5000)
    MIN_BET = 10.0                   # Minimum stake

    # Edge thresholds
    MIN_EDGE = 0.02                  # Minimum 2% edge required

    # Daily exposure
    MAX_DAILY_EXPOSURE = 0.50        # Normal: max 50% bankroll per day
    MAX_DAILY_EXPOSURE_DRAWDOWN = 0.30  # During drawdown: max 30%
    MAX_TOTAL_PENDING_EXPOSURE = 1.00   # Across all unsettled tickets
    MAX_TOTAL_PENDING_EXPOSURE_DRAWDOWN = 0.60
    MAX_MATCH_EXPOSURE = 0.15        # Max exposure on one match

    # Drawdown protection
    DRAWDOWN_THRESHOLD = 0.15        # 15% drawdown triggers conservative mode
    DRAWDOWN_SEVERE = 0.25           # 25% drawdown triggers emergency mode
    EMERGENCY_MAX_BET_PCT = 0.03     # Max 3% in emergency mode
    EMERGENCY_MAX_DAILY = 0.15       # Max 15% daily exposure in emergency
    EMERGENCY_MAX_TOTAL_PENDING = 0.30

    # Session tracking
    SAVE_PATH: str = 'data/bankroll.json'

    def __init__(self, initial_capital: float = 1000.0,
                 save_path: str = 'data/bankroll.json'):
        self.initial_capital = initial_capital
        self.current_capital = initial_capital
        self.history: List[Bet] = []
        self.SAVE_PATH = save_path
        self.save_path = save_path  # alias
        self._equity_curve: List[float] = [initial_capital]

        # Runtime state
        self._consecutive_losses: int = 0
        self._daily_stake_total: float = 0.0
        self._current_date: str = ''
        self.risk_profile: str = 'unconfigured'
        self.risk_profile_requested: str = ''
        self.risk_profile_label: str = 'Unconfigured'
        self.risk_profile_notes: List[str] = []

        self._load()

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------

    def _load(self):
        """Load previous state if exists. Falls back to .bak if primary corrupted."""
        load_path = os.path.abspath(self.SAVE_PATH)
        backup_path = load_path + '.bak'

        data = None
        for attempt, path in enumerate([load_path, backup_path]):
            if not os.path.exists(path):
                continue
            try:
                with open(path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                if attempt > 0:
                    print(f"Bankroll recovered from backup.")
                break
            except json.JSONDecodeError as e:
                print(f"JSON parse error in {os.path.basename(path)}: {e}")
                continue
            except (IOError, OSError) as e:
                print(f"File error in {os.path.basename(path)}: {e}")
                continue

        if data is None:
            print("Bankroll data could not be loaded. Starting fresh.")
            self.history = []
            self._equity_curve = [self.initial_capital]
            return

        try:
            self.current_capital = float(data.get('current_capital', self.initial_capital))
            self.initial_capital = float(data.get('initial_capital', self.initial_capital))

            if self.current_capital < 0:
                print("Negative capital detected, resetting to initial.")
                self.current_capital = self.initial_capital

            self.history = []
            for i, b in enumerate(data.get('history', [])):
                try:
                    bet = Bet(
                        date=str(b.get('date', '')),
                        match=str(b.get('match', '')),
                        bet_type=str(b.get('bet_type', 'home')),
                        odds=float(b.get('odds', 1.0)),
                        stake=float(b.get('stake', 0)),
                        model_prob=float(b.get('model_prob', 0)),
                        kelly_fraction=float(b.get('kelly_fraction', 0)),
                        edge=float(b.get('edge', 0)),
                        confidence=str(b.get('confidence', 'low')),
                        market=str(b.get('market', '1X2')),
                        result=b.get('result') if b.get('result') is not None else None,
                        profit=float(b['profit']) if b.get('profit') is not None else None,
                        bet_id=str(b.get('bet_id', '')),
                        placed_at=str(b.get('placed_at', '')),
                        settled_at=b.get('settled_at') if b.get('settled_at') is not None else None,
                        notes=str(b.get('notes', '')),
                        legs=[dict(x) for x in b.get('legs', []) if isinstance(x, dict)],
                        book_snapshot=dict(b.get('book_snapshot', {})) if isinstance(b.get('book_snapshot', {}), dict) else {},
                        review_snapshot=dict(b.get('review_snapshot', {})) if isinstance(b.get('review_snapshot', {}), dict) else {},
                        decision_snapshot=dict(b.get('decision_snapshot', {})) if isinstance(b.get('decision_snapshot', {}), dict) else {},
                        source_snapshot_hash=str(b.get('source_snapshot_hash', '')),
                        strategy_version=str(b.get('strategy_version', 'v4')),
                    )
                    if not bet.bet_id:
                        bet.bet_id = self._make_bet_id(bet, i)
                    self.history.append(bet)
                except (KeyError, ValueError, TypeError) as e:
                    print(f"Skipping corrupted bet #{i}: {e}")
                    continue

            # Rebuild equity curve
            self._equity_curve = [self.initial_capital]
            running = self.initial_capital
            for bet in self.history:
                if bet.profit is not None:
                    running += bet.profit
                self._equity_curve.append(running)

            # Recover consecutive losses
            self._consecutive_losses = 0
            for bet in reversed(self.history):
                if bet.result == 'loss':
                    self._consecutive_losses += 1
                elif bet.result is not None:
                    break

        except (KeyError, TypeError, ValueError) as e:
            print(f"Bankroll data structure error: {e}. Starting fresh.")
            self.history = []
            self._equity_curve = [self.initial_capital]

    def save(self):
        """Persist current state with atomic write and backup."""
        data = {
            'initial_capital': self.initial_capital,
            'current_capital': self.current_capital,
            'history': [{
                'bet_id': b.bet_id,
                'date': b.date,
                'match': b.match,
                'bet_type': b.bet_type,
                'odds': b.odds,
                'stake': b.stake,
                'model_prob': b.model_prob,
                'kelly_fraction': b.kelly_fraction,
                'edge': b.edge,
                'confidence': b.confidence,
                'market': b.market,
                'result': b.result,
                'profit': b.profit,
                'placed_at': b.placed_at,
                'settled_at': b.settled_at,
                'notes': b.notes,
                'legs': b.legs,
                'book_snapshot': b.book_snapshot,
                'review_snapshot': b.review_snapshot,
                'decision_snapshot': b.decision_snapshot,
                'source_snapshot_hash': b.source_snapshot_hash,
                'strategy_version': b.strategy_version,
            } for b in self.history],
        }
        save_path = os.path.abspath(self.SAVE_PATH)
        os.makedirs(os.path.dirname(save_path), exist_ok=True)

        # Atomic write: write to .tmp, backup old, rename
        tmp_path = save_path + '.tmp'
        with open(tmp_path, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2, ensure_ascii=False)

        if os.path.exists(save_path):
            try:
                os.replace(save_path, save_path + '.bak')
            except OSError:
                pass

        os.replace(tmp_path, save_path)

    # ------------------------------------------------------------------
    # Risk state
    # ------------------------------------------------------------------

    @property
    def peak_capital(self) -> float:
        return max(self._equity_curve) if self._equity_curve else self.current_capital

    @property
    def pending_bets(self) -> List[Bet]:
        return [b for b in self.history if b.result is None]

    @property
    def pending_exposure(self) -> float:
        return sum(max(0.0, b.stake) for b in self.pending_bets)

    @property
    def settled_bets(self) -> List[Bet]:
        """Settled bets excluding capital injections and other non-bet records."""
        return [b for b in self.history
                if b.result is not None and b.result not in ('injection',)]

    @property
    def current_drawdown(self) -> float:
        peak = self.peak_capital
        if peak <= 0:
            return 0.0
        return (peak - self.current_capital) / peak

    @property
    def drawdown_mode(self) -> str:
        """Current drawdown severity level."""
        dd = self.current_drawdown
        if dd >= self.DRAWDOWN_SEVERE:
            return 'emergency'
        elif dd >= self.DRAWDOWN_THRESHOLD:
            return 'cautious'
        return 'normal'

    # ------------------------------------------------------------------
    # Core calculations
    # ------------------------------------------------------------------

    def edge(self, model_prob: float, odds: float) -> float:
        """Expected value: model_prob * odds - 1"""
        return model_prob * odds - 1.0

    def kelly_full(self, model_prob: float, odds: float) -> float:
        """Full Kelly criterion: f* = (bp - q) / b"""
        b = odds - 1.0
        if b <= 0:
            return 0.0
        p = model_prob
        q = 1.0 - p
        kelly = (b * p - q) / b
        return max(0.0, kelly)

    def adaptive_kelly_fraction(self, edge_pct: float, confidence: str = 'low',
                                 model_prob: float = None, odds: float = None) -> float:
        """Compute adaptive Kelly fraction with uncertainty discount.

        Args:
            edge_pct: edge as decimal (e.g. 0.15 = 15%)
            confidence: 'high'/'medium'/'low'
            model_prob: model-implied probability
            odds: actual market odds (used for SE calculation, not 1/model_prob)
        """
        if edge_pct < self.MIN_EDGE:
            return 0.0

        # Edge-based scaling
        edge_ratio = (edge_pct - self.MIN_EDGE) / self.KELLY_EDGE_SCALE
        fraction = self.KELLY_BASE + (self.KELLY_MAX - self.KELLY_BASE) * (1.0 - math.exp(-edge_ratio))
        fraction = min(fraction, self.KELLY_MAX)

        # Uncertainty discount with dynamic N_eff: grows as we settle bets.
        settled_count = len(self.settled_bets)
        dynamic_n_eff = self.UNCERTAINTY_N_EFF + settled_count
        if model_prob is not None and 0 < model_prob < 1 and odds is not None and odds > 1.0:
            se_p = math.sqrt(model_prob * (1.0 - model_prob) / dynamic_n_eff)
            # Use actual market odds for SE, not 1/model_prob.
            # Using fair odds systematically underestimates SE for +EV bets
            # (where odds > 1/model_prob), making SNR look artificially high.
            se_edge = odds * se_p
            snr = abs(edge_pct) / se_edge if se_edge > 0 else 999
            uncertainty_discount = 1.0 / (1.0 + 1.0 / (snr * snr)) if snr > 0 else 0.0
            uncertainty_discount = max(self.UNCERTAINTY_MIN_DISCOUNT, uncertainty_discount)
        else:
            uncertainty_discount = 0.5

        fraction *= uncertainty_discount

        # Confidence modifier
        conf_mult = {'high': 1.2, 'medium': 1.0, 'low': 0.8}
        fraction *= conf_mult.get(confidence, 1.0)

        # Drawdown modifier
        mode = self.drawdown_mode
        if mode == 'emergency':
            fraction *= 0.3
        elif mode == 'cautious':
            fraction *= 0.6

        # Consecutive loss protection: reduce sizing during cold streaks.
        # The counter tracks losses only (not pushes) and resets on any win.
        if self._consecutive_losses >= 5:
            fraction *= 0.25  # 5+ consecutive losses → emergency cut
        elif self._consecutive_losses >= 3:
            fraction *= 0.55  # 3-4 consecutive losses → cautious cut

        return min(fraction, self.KELLY_MAX)

    def max_bet_for_confidence(self, confidence: str) -> float:
        """Maximum bet amount for a given confidence tier."""
        mode = self.drawdown_mode
        if mode == 'emergency':
            return min(
                self.current_capital * self.EMERGENCY_MAX_BET_PCT,
                self.current_capital * self.MAX_ABSOLUTE_BET_PCT * 0.5,
            )

        pct_map = {
            'high': self.MAX_BET_PCT_HIGH,
            'medium': self.MAX_BET_PCT_MEDIUM,
            'low': self.MAX_BET_PCT_LOW,
        }
        max_pct = pct_map.get(confidence, self.MAX_BET_PCT_LOW)
        # Dynamic cap: the tighter of %-of-bankroll and the absolute ¥ cap
        dynamic_abs = self.current_capital * self.MAX_ABSOLUTE_BET_PCT
        return min(self.current_capital * max_pct, dynamic_abs)

    def daily_exposure_limit(self) -> float:
        """Total exposure limit for today."""
        if self.drawdown_mode == 'emergency':
            return self.current_capital * self.EMERGENCY_MAX_DAILY
        elif self.drawdown_mode == 'cautious':
            return self.current_capital * self.MAX_DAILY_EXPOSURE_DRAWDOWN
        return self.current_capital * self.MAX_DAILY_EXPOSURE

    def total_pending_exposure_limit(self) -> float:
        """Total unsettled exposure limit across all dates."""
        if self.drawdown_mode == 'emergency':
            pct = self.EMERGENCY_MAX_TOTAL_PENDING
        elif self.drawdown_mode == 'cautious':
            pct = self.MAX_TOTAL_PENDING_EXPOSURE_DRAWDOWN
        else:
            pct = self.MAX_TOTAL_PENDING_EXPOSURE
        return self.current_capital * pct

    def available_total_pending_exposure(self) -> float:
        """Remaining exposure capacity across all unsettled tickets."""
        return max(0.0, self.total_pending_exposure_limit() - self.pending_exposure)

    def date_exposure(self, bet_date: str, include_pending: bool = True) -> float:
        """Stake already exposed on a match/bet date."""
        return sum(
            b.stake for b in self.history
            if b.date == bet_date and (include_pending or b.result is not None)
        )

    def available_daily_exposure(self, bet_date: Optional[str] = None) -> float:
        """Remaining daily exposure after existing pending/recorded exposure."""
        if bet_date:
            used = self.date_exposure(bet_date, include_pending=True)
        else:
            used = self.pending_exposure + self._daily_stake_total
        return max(0.0, self.daily_exposure_limit() - used)

    def recommended_stake(self, model_prob: float, odds: float,
                          confidence: str = 'low',
                          bet_date: Optional[str] = None,
                          extra_exposure: float = 0.0) -> Tuple[float, float, Dict]:
        """Calculate recommended stake with full risk analysis."""
        edge_pct = self.edge(model_prob, odds)
        kelly_full = self.kelly_full(model_prob, odds)

        if edge_pct < self.MIN_EDGE or kelly_full <= 0:
            return 0.0, edge_pct, {
                'edge': edge_pct,
                'kelly_full': kelly_full,
                'kelly_fractional': 0.0,
                'reason': f"Below minimum edge {self.MIN_EDGE:.0%}" if edge_pct < self.MIN_EDGE else "No positive edge",
                'current_bankroll': self.current_capital,
                'drawdown_mode': self.drawdown_mode,
                'max_allowed': 0.0,
            }

        kelly_frac = self.adaptive_kelly_fraction(edge_pct, confidence, model_prob, odds)
        kelly_stake = kelly_full * kelly_frac * self.current_capital

        max_by_conf = self.max_bet_for_confidence(confidence)
        max_by_exposure = self.available_daily_exposure(bet_date) - extra_exposure
        max_by_total_pending = self.available_total_pending_exposure() - extra_exposure
        effective_max = min(
            max_by_conf,
            max_by_exposure,
            max_by_total_pending,
            self.MAX_ABSOLUTE_BET,
        )

        if kelly_stake < self.MIN_BET:
            stake = 0.0
            reason = f"Kelly stake too small"
        elif effective_max <= 0:
            stake = 0.0
            reason = "Exposure limit reached"
        else:
            stake = min(kelly_stake, effective_max)
            stake = max(stake, self.MIN_BET) if stake >= self.MIN_BET * 0.8 else 0.0
            profile = getattr(self, 'risk_profile', 'unconfigured')
            reason = f"Value bet ({confidence} confidence, {self.drawdown_mode} mode, {profile} profile)"

        analysis = {
            'edge': edge_pct,
            'kelly_full': kelly_full,
            'kelly_fractional': kelly_frac,
            'kelly_stake_raw': kelly_stake,
            'reason': reason,
            'current_bankroll': self.current_capital,
            'drawdown_mode': self.drawdown_mode,
            'consecutive_losses': self._consecutive_losses,
            'max_by_confidence': max_by_conf,
            'max_by_exposure': max_by_exposure,
            'max_by_total_pending': max_by_total_pending,
            'pending_exposure': self.pending_exposure,
            'bet_date': bet_date,
            'risk_profile': getattr(self, 'risk_profile', 'unconfigured'),
        }

        return stake, edge_pct, analysis

    # ------------------------------------------------------------------
    # Bet lifecycle
    # ------------------------------------------------------------------

    def place_bet(self, date: str, match: str, bet_type: str, odds: float,
                  model_prob: float, stake: float, confidence: str = 'low',
                  market: str = '1X2', persist: bool = False,
                  notes: str = '',
                  legs: Optional[List[Dict[str, Any]]] = None,
                  book_snapshot: Optional[Dict[str, Any]] = None,
                  decision_snapshot: Optional[Dict[str, Any]] = None,
                  source_snapshot_hash: str = '',
                  strategy_version: str = 'v4') -> Bet:
        """Record a bet placement."""
        edge_pct = self.edge(model_prob, odds)
        kf = self.kelly_full(model_prob, odds)
        actual_kelly_frac = stake / (self.current_capital * kf) if kf > 0 else 0
        book_snapshot_payload = dict(book_snapshot or {})
        decision_snapshot_payload = dict(decision_snapshot or {})

        if not source_snapshot_hash and book_snapshot_payload:
            import hashlib
            try:
                raw = json.dumps(book_snapshot_payload, sort_keys=True, ensure_ascii=False)
                source_snapshot_hash = hashlib.sha1(raw.encode('utf-8')).hexdigest()[:12]
            except TypeError:
                source_snapshot_hash = ''

        bet = Bet(
            date=date,
            match=match,
            bet_type=bet_type,
            odds=odds,
            stake=stake,
            model_prob=model_prob,
            kelly_fraction=actual_kelly_frac,
            edge=edge_pct,
            confidence=confidence,
            market=market,
            placed_at=datetime.now().isoformat(timespec='seconds'),
            notes=notes,
            legs=[dict(x) for x in (legs or []) if isinstance(x, dict)],
            book_snapshot=book_snapshot_payload,
            decision_snapshot=decision_snapshot_payload,
            source_snapshot_hash=source_snapshot_hash,
            strategy_version=strategy_version or 'v4',
        )
        bet.bet_id = self._make_bet_id(bet, len(self.history))

        if date != self._current_date:
            self._current_date = date
            self._daily_stake_total = stake
        else:
            self._daily_stake_total += stake

        if persist:
            self.history.append(bet)
            self.save()

        return bet

    def update_review_snapshot(self, bet: Bet, snapshot: Dict[str, Any], persist: bool = True):
        """Persist the latest odds/CLV/review state for a bet."""
        bet.review_snapshot = dict(snapshot or {})
        if persist:
            if not any(existing is bet for existing in self.history):
                self.history.append(bet)
            self.save()

    def update_decision_snapshot(self, bet: Bet, snapshot: Dict[str, Any], persist: bool = True):
        """Persist the latest decision metadata for a bet."""
        bet.decision_snapshot = dict(snapshot or {})
        if persist:
            if not any(existing is bet for existing in self.history):
                self.history.append(bet)
            self.save()

    def settle_bet(self, bet: Bet, result: str):
        """Settle a bet. result: 'win', 'loss', 'half_win', 'half_loss', 'push'"""
        if bet.result is not None:
            raise ValueError(f"Bet {bet.bet_id or bet.match} is already settled as {bet.result}.")

        settlement = {
            'win': lambda: bet.stake * (bet.odds - 1.0),
            'half_win': lambda: bet.stake * (bet.odds - 1.0) / 2.0,
            'loss': lambda: -bet.stake,
            'half_loss': lambda: -bet.stake / 2.0,
            'push': lambda: 0.0,
        }

        if result not in settlement:
            raise ValueError(f"Unknown result: {result}. Use win/loss/half_win/half_loss/push.")

        bet.result = result
        bet.profit = settlement[result]()
        self.current_capital += bet.profit
        self._equity_curve.append(self.current_capital)
        bet.settled_at = datetime.now().isoformat(timespec='seconds')

        if result == 'loss':
            self._consecutive_losses += 1
        elif result != 'push':
            self._consecutive_losses = 0

        if not any(existing is bet for existing in self.history):
            # Backtest callers may settle a freshly created non-persisted Bet.
            self.history.append(bet)
        self.save()

    # ------------------------------------------------------------------
    # Statistics
    # ------------------------------------------------------------------

    def stats(self) -> BankrollStats:
        """Comprehensive statistics."""
        # Exclude capital injections and other non-bet records
        settled = [b for b in self.history if b.result is not None and b.result not in ('injection',)]
        pending = [b for b in self.history if b.result is None and b.result not in ('injection',)]
        wins = [b for b in settled if b.result == 'win']
        losses = [b for b in settled if b.result == 'loss']
        pending_stake = sum(b.stake for b in pending)
        total_exposure = pending_stake
        today = datetime.now().date().isoformat()
        today_exposure = self.date_exposure(today, include_pending=True)
        available_for_daily = min(
            max(0.0, self.daily_exposure_limit() - today_exposure),
            self.available_total_pending_exposure(),
        )

        if not settled:
            return BankrollStats(
                initial_capital=self.initial_capital,
                current_capital=self.current_capital,
                growth=(self.current_capital - self.initial_capital) / self.initial_capital,
                total_profit=0.0,
                roi=0.0,
                total_bets=0,
                pending=len(pending),
                wins=0, losses=0, pushes=0, half_wins=0, half_losses=0,
                win_rate=0.0,
                total_staked=0.0,
                pending_stake=pending_stake,
                total_exposure=total_exposure,
                available_for_daily=available_for_daily,
                peak_capital=self.peak_capital,
                current_drawdown=self.current_drawdown,
                max_drawdown=self._max_drawdown(),
                sharpe_ratio=0.0,
                profit_factor=0.0,
                avg_edge=0.0,
                avg_odds=0.0,
                by_confidence={},
                equity_curve=self._equity_curve.copy(),
            )

        total_staked = sum(b.stake for b in settled)
        total_profit = sum(b.profit for b in settled if b.profit is not None)
        gross_profit = sum(b.profit for b in settled if b.profit is not None and b.profit > 0)
        gross_loss = abs(sum(b.profit for b in settled if b.profit is not None and b.profit < 0)) or 0

        by_conf = {}
        for conf in ('high', 'medium', 'low'):
            conf_bets = [b for b in settled if b.confidence == conf]
            if conf_bets:
                conf_wins = sum(1 for b in conf_bets if b.result == 'win')
                conf_profit = sum(b.profit for b in conf_bets if b.profit is not None)
                by_conf[conf] = {
                    'bets': len(conf_bets),
                    'wins': conf_wins,
                    'win_rate': conf_wins / len(conf_bets) if conf_bets else 0,
                    'profit': conf_profit,
                    'roi': conf_profit / sum(b.stake for b in conf_bets) if conf_bets else 0,
                }

        if len(settled) >= 3:
            returns = [(b.profit / b.stake) for b in settled if b.profit is not None and b.stake > 0]
            if returns:
                mean_ret = sum(returns) / len(returns)
                if len(returns) > 1:
                    var = sum((r - mean_ret) ** 2 for r in returns) / (len(returns) - 1)
                    std_ret = math.sqrt(var) if var > 0 else 0.01
                    sharpe = mean_ret / std_ret * math.sqrt(len(settled))
                else:
                    sharpe = 0.0
            else:
                sharpe = 0.0
        else:
            sharpe = 0.0

        return BankrollStats(
            initial_capital=self.initial_capital,
            current_capital=self.current_capital,
            growth=(self.current_capital - self.initial_capital) / self.initial_capital,
            total_profit=total_profit,
            roi=total_profit / total_staked if total_staked > 0 else 0.0,
            total_bets=len(settled),
            pending=len(pending),
            wins=len(wins),
            losses=len(losses),
            pushes=sum(1 for b in settled if b.result == 'push'),
            half_wins=sum(1 for b in settled if b.result == 'half_win'),
            half_losses=sum(1 for b in settled if b.result == 'half_loss'),
            win_rate=len(wins) / len(settled) if settled else 0.0,
            total_staked=total_staked,
            pending_stake=pending_stake,
            total_exposure=total_exposure,
            available_for_daily=available_for_daily,
            peak_capital=self.peak_capital,
            current_drawdown=self.current_drawdown,
            max_drawdown=self._max_drawdown(),
            sharpe_ratio=sharpe,
            profit_factor=gross_profit / gross_loss if gross_loss > 0 else float('inf'),
            avg_edge=sum(b.edge for b in settled) / len(settled) if settled else 0.0,
            avg_odds=sum(b.odds for b in settled) / len(settled) if settled else 0.0,
            by_confidence=by_conf,
            equity_curve=self._equity_curve.copy(),
        )

    def _max_drawdown(self) -> float:
        """Compute maximum historical drawdown from equity curve."""
        if len(self._equity_curve) < 2:
            return 0.0
        peak = self._equity_curve[0]
        max_dd = 0.0
        for val in self._equity_curve:
            if val > peak:
                peak = val
            dd = (peak - val) / peak if peak > 0 else 0
            if dd > max_dd:
                max_dd = dd
        return max_dd

    def summary(self) -> str:
        """One-line summary of bankroll state."""
        s = self.stats()
        mode = self.drawdown_mode
        mode_emoji = {'normal': 'green', 'cautious': 'yellow', 'emergency': 'red'}[mode]
        return (
            f"${self.current_capital:.0f} ({s.growth:+.1%}) | "
            f"{mode_emoji} {mode} | "
            f"{s.total_bets} settled/{s.pending} pending ({s.win_rate:.0%} WR) | "
            f"DD: {s.current_drawdown:.1%} | "
            f"Sharpe: {s.sharpe_ratio:.2f}"
        )

    def _make_bet_id(self, bet: Bet, index: int) -> str:
        """Create a stable-ish local id from deterministic bet fields."""
        raw = f"{bet.date}|{bet.match}|{bet.bet_type}|{bet.market}|{bet.odds}|{bet.stake}|{index}"
        import hashlib
        return hashlib.sha1(raw.encode('utf-8')).hexdigest()[:10]


# ---------------------------------------------------------------------------
# Demo
# ---------------------------------------------------------------------------

def main():
    br = Bankroll(initial_capital=1000)

    print("=" * 60)
    print("  ADAPTIVE KELLY -- Stake Sizing Demo")
    print("=" * 60)
    print()

    scenarios = [
        (0.45, 2.50, 'medium', 'Medium edge draw bet'),
        (0.65, 1.72, 'high', 'Strong home favorite signal'),
        (0.25, 5.00, 'low', 'Longshot away value'),
        (0.50, 1.95, 'medium', 'Tight match, slight edge'),
    ]

    for prob, odds, conf, desc in scenarios:
        stake, edge, analysis = br.recommended_stake(prob, odds, conf)
        kf = analysis['kelly_fractional']
        print(f"  {desc}")
        print(f"    P={prob:.0%} @ {odds:.2f} -> edge={edge:+.1%}, "
              f"stake={stake:.0f}, Kelly frac={kf:.3f}, "
              f"mode={analysis['drawdown_mode']}")


if __name__ == '__main__':
    main()
