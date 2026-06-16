"""
Bankroll management with integrity checks, replay-backed state, and enforced
risk limits for all persisted ticket writes.
"""

from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from core import normalize_team_name, write_json_atomically


@dataclass
class Bet:
    date: str
    match: str
    bet_type: str
    odds: float
    stake: float
    model_prob: float
    kelly_fraction: float
    edge: float = 0.0
    confidence: str = "low"
    market: str = "1X2"
    result: Optional[str] = None
    profit: Optional[float] = None
    bet_id: str = ""
    placed_at: str = ""
    settled_at: Optional[str] = None
    notes: str = ""
    legs: List[Dict[str, Any]] = field(default_factory=list)
    book_snapshot: Dict[str, Any] = field(default_factory=dict)
    review_snapshot: Dict[str, Any] = field(default_factory=dict)
    decision_snapshot: Dict[str, Any] = field(default_factory=dict)
    source_snapshot_hash: str = ""
    strategy_version: str = "v5"
    raw_match_key: str = ""
    manual_settlement_required: bool = False
    imported: bool = False
    source_type: str = "system"
    import_batch_id: str = ""
    import_reason: str = ""


@dataclass
class BankrollStats:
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
    current_drawdown: float
    max_drawdown: float
    sharpe_ratio: float
    profit_factor: float
    avg_edge: float
    avg_odds: float
    by_confidence: Dict[str, dict]
    equity_curve: List[float]


class BankrollIntegrityError(ValueError):
    """Raised when persisted bankroll state disagrees with replayed history."""


class Bankroll:
    KELLY_BASE = 0.15
    KELLY_MAX = 0.40
    KELLY_EDGE_SCALE = 0.08
    UNCERTAINTY_N_EFF = 32
    UNCERTAINTY_MIN_DISCOUNT = 0.25
    MAX_BET_PCT_HIGH = 0.15
    MAX_BET_PCT_MEDIUM = 0.10
    MAX_BET_PCT_LOW = 0.05
    MAX_ABSOLUTE_BET = 300.0
    MAX_ABSOLUTE_BET_PCT = 0.07
    MIN_BET = 10.0
    MIN_EDGE = 0.02
    MAX_DAILY_EXPOSURE = 0.50
    MAX_DAILY_EXPOSURE_DRAWDOWN = 0.30
    MAX_TOTAL_PENDING_EXPOSURE = 1.00
    MAX_TOTAL_PENDING_EXPOSURE_DRAWDOWN = 0.60
    MAX_MATCH_EXPOSURE = 0.15
    DRAWDOWN_THRESHOLD = 0.15
    DRAWDOWN_SEVERE = 0.25
    EMERGENCY_MAX_BET_PCT = 0.03
    EMERGENCY_MAX_DAILY = 0.15
    EMERGENCY_MAX_TOTAL_PENDING = 0.30

    VALID_RESULTS = {"win", "loss", "half_win", "half_loss", "push", "injection"}
    SAVE_PATH: str = "data/bankroll.json"

    def __init__(
        self,
        initial_capital: float = 1000.0,
        save_path: str = "data/bankroll.json",
        *,
        strict_load: bool = False,
    ):
        self.initial_capital = float(initial_capital)
        self.current_capital = float(initial_capital)
        self.history: List[Bet] = []
        self.SAVE_PATH = save_path
        self.save_path = save_path
        self._equity_curve: List[float] = [self.initial_capital]
        self._consecutive_losses: int = 0
        self._daily_stake_total: float = 0.0
        self._current_date: str = ""
        self._last_integrity_report: Dict[str, Any] = {}
        self.risk_profile: str = "unconfigured"
        self.risk_profile_requested: str = ""
        self.risk_profile_label: str = "Unconfigured"
        self.risk_profile_notes: List[str] = []
        self._strict_load = strict_load
        self._load()

    # ------------------------------------------------------------------
    # Persistence / integrity
    # ------------------------------------------------------------------

    def _load(self) -> None:
        load_path = os.path.abspath(self.SAVE_PATH)
        backup_path = load_path + ".bak"
        data = None
        used_backup = False
        for path in (load_path, backup_path):
            if not os.path.exists(path):
                continue
            try:
                with open(path, "r", encoding="utf-8") as handle:
                    data = json.load(handle)
                used_backup = path == backup_path
                break
            except (json.JSONDecodeError, OSError, IOError):
                continue

        if data is None:
            self.history = []
            self.current_capital = self.initial_capital
            self._equity_curve = [self.initial_capital]
            return

        if used_backup:
            print("Bankroll recovered from backup.")

        history_payload = data.get("history", [])
        self.initial_capital = float(data.get("initial_capital", self.initial_capital))
        self.current_capital = float(data.get("current_capital", self.initial_capital))
        self.history = self._deserialize_history(history_payload)
        self._rebuild_runtime_state(persisted_current=self.current_capital)

        report = self.validate_integrity()
        self._last_integrity_report = report
        if not report["ok"]:
            if self._strict_load:
                raise BankrollIntegrityError(report["message"])
            self.current_capital = report["recomputed_capital"]
            self._equity_curve = report["equity_curve"]

    def _deserialize_history(self, raw_history: List[Dict[str, Any]]) -> List[Bet]:
        history: List[Bet] = []
        for i, raw in enumerate(raw_history):
            try:
                bet = Bet(
                    date=str(raw.get("date", "")),
                    match=self._normalize_match_name(str(raw.get("match", ""))),
                    bet_type=str(raw.get("bet_type", "home")),
                    odds=float(raw.get("odds", 1.0)),
                    stake=float(raw.get("stake", 0.0)),
                    model_prob=float(raw.get("model_prob", 0.0)),
                    kelly_fraction=float(raw.get("kelly_fraction", 0.0)),
                    edge=float(raw.get("edge", 0.0)),
                    confidence=str(raw.get("confidence", "low")),
                    market=str(raw.get("market", "1X2")),
                    result=raw.get("result") if raw.get("result") is not None else None,
                    profit=float(raw["profit"]) if raw.get("profit") is not None else None,
                    bet_id=str(raw.get("bet_id", "")),
                    placed_at=str(raw.get("placed_at", "")),
                    settled_at=raw.get("settled_at") if raw.get("settled_at") is not None else None,
                    notes=str(raw.get("notes", "")),
                    legs=self._normalize_legs(raw.get("legs", [])),
                    book_snapshot=self._coerce_dict(raw.get("book_snapshot")),
                    review_snapshot=self._coerce_dict(raw.get("review_snapshot")),
                    decision_snapshot=self._coerce_dict(raw.get("decision_snapshot")),
                    source_snapshot_hash=str(raw.get("source_snapshot_hash", "")),
                    strategy_version=str(raw.get("strategy_version", "v5")),
                    raw_match_key=str(raw.get("raw_match_key", raw.get("match", ""))),
                    manual_settlement_required=bool(raw.get("manual_settlement_required", False)),
                    imported=bool(raw.get("imported", False)),
                    source_type=str(raw.get("source_type", "system")),
                    import_batch_id=str(raw.get("import_batch_id", "")),
                    import_reason=str(raw.get("import_reason", "")),
                )
                if not bet.bet_id:
                    bet.bet_id = self._make_bet_id(bet, i)
                history.append(bet)
            except (TypeError, ValueError, KeyError) as exc:
                print(f"Skipping corrupted bet #{i}: {exc}")
        return history

    @staticmethod
    def _coerce_dict(value: Any) -> Dict[str, Any]:
        return dict(value) if isinstance(value, dict) else {}

    def _normalize_match_name(self, match: str) -> str:
        if " vs " not in match:
            return match
        home, away = match.split(" vs ", 1)
        return f"{normalize_team_name(home)} vs {normalize_team_name(away)}"

    def _normalize_legs(self, legs: Any) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for leg in legs or []:
            if not isinstance(leg, dict):
                continue
            leg_copy = dict(leg)
            if leg_copy.get("match"):
                leg_copy["match"] = self._normalize_match_name(str(leg_copy["match"]))
            if leg_copy.get("home") and leg_copy.get("away"):
                leg_copy["home"] = normalize_team_name(str(leg_copy["home"]))
                leg_copy["away"] = normalize_team_name(str(leg_copy["away"]))
            if "status" not in leg_copy:
                leg_copy["status"] = "pending"
            out.append(leg_copy)
        return out

    def _rebuild_runtime_state(self, *, persisted_current: Optional[float] = None) -> None:
        report = self._replay_history(current_capital_hint=persisted_current)
        self.current_capital = report["recomputed_capital"]
        self._equity_curve = report["equity_curve"]
        self._consecutive_losses = report["consecutive_losses"]

    def _replay_history(self, *, current_capital_hint: Optional[float] = None) -> Dict[str, Any]:
        running = self.initial_capital
        equity = [self.initial_capital]
        consecutive_losses = 0
        for bet in self.history:
            if bet.result is not None and bet.result not in self.VALID_RESULTS:
                raise BankrollIntegrityError(f"Unknown bet result in history: {bet.result}")
            if bet.profit is not None and bet.result != "injection":
                running += bet.profit
            equity.append(running)
            if bet.result in ("loss", "half_loss"):
                consecutive_losses += 1
            elif bet.result not in (None, "push", "injection"):
                consecutive_losses = 0
        return {
            "recomputed_capital": running,
            "equity_curve": equity,
            "consecutive_losses": consecutive_losses,
            "persisted_current_capital": current_capital_hint,
        }

    def validate_integrity(self) -> Dict[str, Any]:
        replay = self._replay_history(current_capital_hint=self.current_capital)
        persisted = self.current_capital
        recomputed = replay["recomputed_capital"]
        delta = recomputed - persisted
        ok = abs(delta) < 1e-6
        return {
            "ok": ok,
            "persisted_capital": persisted,
            "recomputed_capital": recomputed,
            "delta": delta,
            "message": (
                "bankroll history is consistent"
                if ok
                else f"Persisted current_capital {persisted:.2f} != replayed {recomputed:.2f} (delta {delta:+.2f})"
            ),
            "equity_curve": replay["equity_curve"],
        }

    def save(self) -> None:
        report = self.validate_integrity()
        if not report["ok"]:
            self.current_capital = report["recomputed_capital"]
            self._equity_curve = report["equity_curve"]

        payload = {
            "schema_version": "v2",
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "generated_by": "Bankroll.save",
            "initial_capital": self.initial_capital,
            "current_capital": self.current_capital,
            "integrity": {
                "validated_at": datetime.now().isoformat(timespec="seconds"),
                "recomputed_capital": self.current_capital,
                "ok": True,
            },
            "history": [self._serialize_bet(bet) for bet in self.history],
        }
        write_json_atomically(self.SAVE_PATH, payload, backup=True)

    def _serialize_bet(self, bet: Bet) -> Dict[str, Any]:
        return {
            "bet_id": bet.bet_id,
            "date": bet.date,
            "match": bet.match,
            "raw_match_key": bet.raw_match_key or bet.match,
            "bet_type": bet.bet_type,
            "odds": bet.odds,
            "stake": bet.stake,
            "model_prob": bet.model_prob,
            "kelly_fraction": bet.kelly_fraction,
            "edge": bet.edge,
            "confidence": bet.confidence,
            "market": bet.market,
            "result": bet.result,
            "profit": bet.profit,
            "placed_at": bet.placed_at,
            "settled_at": bet.settled_at,
            "notes": bet.notes,
            "legs": bet.legs,
            "book_snapshot": bet.book_snapshot,
            "review_snapshot": bet.review_snapshot,
            "decision_snapshot": bet.decision_snapshot,
            "source_snapshot_hash": bet.source_snapshot_hash,
            "strategy_version": bet.strategy_version,
            "manual_settlement_required": bet.manual_settlement_required,
            "imported": bet.imported,
            "source_type": bet.source_type,
            "import_batch_id": bet.import_batch_id,
            "import_reason": bet.import_reason,
        }

    # ------------------------------------------------------------------
    # Runtime views
    # ------------------------------------------------------------------

    @property
    def peak_capital(self) -> float:
        return max(self._equity_curve) if self._equity_curve else self.current_capital

    @property
    def pending_bets(self) -> List[Bet]:
        return [bet for bet in self.history if bet.result is None]

    @property
    def pending_exposure(self) -> float:
        return sum(max(0.0, bet.stake) for bet in self.pending_bets)

    @property
    def settled_bets(self) -> List[Bet]:
        return [bet for bet in self.history if bet.result is not None and bet.result != "injection"]

    @property
    def current_drawdown(self) -> float:
        peak = self.peak_capital
        if peak <= 0:
            return 0.0
        return (peak - self.current_capital) / peak

    @property
    def drawdown_mode(self) -> str:
        if self.current_drawdown >= self.DRAWDOWN_SEVERE:
            return "emergency"
        if self.current_drawdown >= self.DRAWDOWN_THRESHOLD:
            return "cautious"
        return "normal"

    # ------------------------------------------------------------------
    # Core calculations
    # ------------------------------------------------------------------

    def edge(self, model_prob: float, odds: float) -> float:
        return model_prob * odds - 1.0

    def kelly_full(self, model_prob: float, odds: float) -> float:
        b = odds - 1.0
        if b <= 0:
            return 0.0
        q = 1.0 - model_prob
        return max(0.0, ((b * model_prob) - q) / b)

    def adaptive_kelly_fraction(
        self,
        edge_pct: float,
        confidence: str = "low",
        model_prob: Optional[float] = None,
        odds: Optional[float] = None,
    ) -> float:
        if edge_pct < self.MIN_EDGE:
            return 0.0
        edge_ratio = (edge_pct - self.MIN_EDGE) / self.KELLY_EDGE_SCALE
        fraction = self.KELLY_BASE + (self.KELLY_MAX - self.KELLY_BASE) * (1.0 - math.exp(-edge_ratio))
        fraction = min(fraction, self.KELLY_MAX)

        settled_count = len(self.settled_bets)
        dynamic_n_eff = self.UNCERTAINTY_N_EFF + settled_count
        if model_prob is not None and 0 < model_prob < 1 and odds is not None and odds > 1.0:
            se_p = math.sqrt(model_prob * (1.0 - model_prob) / dynamic_n_eff)
            se_edge = odds * se_p
            snr = abs(edge_pct) / se_edge if se_edge > 0 else 999
            uncertainty_discount = 1.0 / (1.0 + 1.0 / (snr * snr)) if snr > 0 else 0.0
            uncertainty_discount = max(self.UNCERTAINTY_MIN_DISCOUNT, uncertainty_discount)
        else:
            uncertainty_discount = 0.5
        fraction *= uncertainty_discount

        confidence_mult = {"high": 1.2, "medium": 1.0, "low": 0.8}.get(confidence, 1.0)
        fraction *= confidence_mult
        if self.drawdown_mode == "emergency":
            fraction *= 0.3
        elif self.drawdown_mode == "cautious":
            fraction *= 0.6

        if self._consecutive_losses >= 5:
            fraction *= 0.25
        elif self._consecutive_losses >= 3:
            fraction *= 0.55
        return min(fraction, self.KELLY_MAX)

    def max_bet_for_confidence(self, confidence: str) -> float:
        if self.drawdown_mode == "emergency":
            return min(
                self.current_capital * self.EMERGENCY_MAX_BET_PCT,
                self.current_capital * self.MAX_ABSOLUTE_BET_PCT * 0.5,
            )
        pct_map = {
            "high": self.MAX_BET_PCT_HIGH,
            "medium": self.MAX_BET_PCT_MEDIUM,
            "low": self.MAX_BET_PCT_LOW,
        }
        dynamic_abs = self.current_capital * self.MAX_ABSOLUTE_BET_PCT
        return min(self.current_capital * pct_map.get(confidence, self.MAX_BET_PCT_LOW), dynamic_abs)

    def daily_exposure_limit(self) -> float:
        if self.drawdown_mode == "emergency":
            return self.current_capital * self.EMERGENCY_MAX_DAILY
        if self.drawdown_mode == "cautious":
            return self.current_capital * self.MAX_DAILY_EXPOSURE_DRAWDOWN
        return self.current_capital * self.MAX_DAILY_EXPOSURE

    def total_pending_exposure_limit(self) -> float:
        if self.drawdown_mode == "emergency":
            pct = self.EMERGENCY_MAX_TOTAL_PENDING
        elif self.drawdown_mode == "cautious":
            pct = self.MAX_TOTAL_PENDING_EXPOSURE_DRAWDOWN
        else:
            pct = self.MAX_TOTAL_PENDING_EXPOSURE
        return self.current_capital * pct

    def available_total_pending_exposure(self) -> float:
        return max(0.0, self.total_pending_exposure_limit() - self.pending_exposure)

    def date_exposure(self, bet_date: str, include_pending: bool = True) -> float:
        return sum(
            bet.stake
            for bet in self.history
            if bet.date == bet_date and (include_pending or bet.result is not None)
        )

    def match_exposure(self, match: str, *, include_pending: bool = True) -> float:
        normalized = self._normalize_match_name(match)
        total = 0.0
        for bet in self.history:
            if not include_pending and bet.result is None:
                continue
            if self._normalize_match_name(bet.match) == normalized:
                total += bet.stake
        return total

    def available_daily_exposure(self, bet_date: Optional[str] = None) -> float:
        used = self.date_exposure(bet_date, include_pending=True) if bet_date else self.pending_exposure + self._daily_stake_total
        return max(0.0, self.daily_exposure_limit() - used)

    def effective_ticket_cap(
        self,
        *,
        confidence: str,
        bet_date: Optional[str] = None,
        match: Optional[str] = None,
        extra_exposure: float = 0.0,
    ) -> Dict[str, float]:
        normalized_match = self._normalize_match_name(match) if match else ""
        max_by_conf = self.max_bet_for_confidence(confidence)
        max_by_absolute = self.MAX_ABSOLUTE_BET
        max_by_dynamic_absolute = self.current_capital * self.MAX_ABSOLUTE_BET_PCT
        max_by_exposure = self.available_daily_exposure(bet_date) - extra_exposure
        max_by_total_pending = self.available_total_pending_exposure() - extra_exposure
        max_by_match = (
            self.current_capital * self.MAX_MATCH_EXPOSURE - self.match_exposure(normalized_match, include_pending=True)
            if normalized_match else self.current_capital * self.MAX_MATCH_EXPOSURE
        )
        effective_max = min(
            max_by_conf,
            max_by_absolute,
            max_by_dynamic_absolute,
            max_by_exposure,
            max_by_total_pending,
            max_by_match,
        )
        return {
            "max_by_confidence": max_by_conf,
            "max_by_absolute": max_by_absolute,
            "max_by_dynamic_absolute": max_by_dynamic_absolute,
            "max_by_exposure": max_by_exposure,
            "max_by_total_pending": max_by_total_pending,
            "max_by_match": max_by_match,
            "effective_max": max(0.0, effective_max),
        }

    def recommended_stake(
        self,
        model_prob: float,
        odds: float,
        confidence: str = "low",
        bet_date: Optional[str] = None,
        extra_exposure: float = 0.0,
    ) -> Tuple[float, float, Dict[str, Any]]:
        edge_pct = self.edge(model_prob, odds)
        kelly_full = self.kelly_full(model_prob, odds)
        if edge_pct < self.MIN_EDGE or kelly_full <= 0:
            return 0.0, edge_pct, {
                "edge": edge_pct,
                "kelly_full": kelly_full,
                "kelly_fractional": 0.0,
                "reason": (
                    f"Below minimum edge {self.MIN_EDGE:.0%}" if edge_pct < self.MIN_EDGE else "No positive edge"
                ),
                "current_bankroll": self.current_capital,
                "drawdown_mode": self.drawdown_mode,
                "max_allowed": 0.0,
            }

        kelly_frac = self.adaptive_kelly_fraction(edge_pct, confidence, model_prob, odds)
        kelly_stake = kelly_full * kelly_frac * self.current_capital
        cap = self.effective_ticket_cap(
            confidence=confidence,
            bet_date=bet_date,
            extra_exposure=extra_exposure,
        )
        effective_max = cap["effective_max"]

        if kelly_stake < self.MIN_BET:
            stake = 0.0
            reason = "Kelly stake too small"
        elif effective_max <= 0:
            stake = 0.0
            reason = "Exposure limit reached"
        else:
            stake = min(kelly_stake, effective_max)
            stake = max(stake, self.MIN_BET) if stake >= self.MIN_BET * 0.8 else 0.0
            reason = f"Value bet ({confidence} confidence, {self.drawdown_mode} mode, {self.risk_profile} profile)"

        return stake, edge_pct, {
            "edge": edge_pct,
            "kelly_full": kelly_full,
            "kelly_fractional": kelly_frac,
            "kelly_stake_raw": kelly_stake,
            "reason": reason,
            "current_bankroll": self.current_capital,
            "drawdown_mode": self.drawdown_mode,
            "consecutive_losses": self._consecutive_losses,
            **cap,
            "pending_exposure": self.pending_exposure,
            "bet_date": bet_date,
            "risk_profile": self.risk_profile,
        }

    # ------------------------------------------------------------------
    # Bet lifecycle
    # ------------------------------------------------------------------

    def _validate_bet_inputs(
        self,
        *,
        date: str,
        match: str,
        bet_type: str,
        odds: float,
        model_prob: float,
        stake: float,
        confidence: str,
        market: str,
        persist: bool,
        allow_bypass: bool = False,
    ) -> None:
        if odds <= 1.0:
            raise ValueError("odds must be > 1.0")
        if not (0.0 < model_prob < 1.0):
            raise ValueError("model_prob must be between 0 and 1")
        if stake <= 0:
            raise ValueError("stake must be > 0")
        if confidence not in {"high", "medium", "low", "none"}:
            raise ValueError(f"unsupported confidence: {confidence}")
        if not date:
            raise ValueError("date is required")
        if not match:
            raise ValueError("match is required")
        if allow_bypass:
            return

        cap = self.effective_ticket_cap(
            confidence=confidence,
            bet_date=date,
            match=match,
        )
        if stake > cap["max_by_absolute"] + 1e-6:
            raise ValueError(f"stake exceeds static absolute cap: {stake:.2f} > {cap['max_by_absolute']:.2f}")
        if stake > cap["max_by_dynamic_absolute"] + 1e-6:
            raise ValueError(f"stake exceeds dynamic absolute cap: {stake:.2f} > {cap['max_by_dynamic_absolute']:.2f}")
        if stake > cap["max_by_confidence"] + 1e-6:
            raise ValueError(f"stake exceeds confidence cap: {stake:.2f} > {cap['max_by_confidence']:.2f}")
        if stake > cap["max_by_exposure"] + 1e-6:
            raise ValueError("stake exceeds daily exposure limit")
        if stake > cap["max_by_total_pending"] + 1e-6:
            raise ValueError("stake exceeds total pending exposure limit")
        if stake > cap["max_by_match"] + 1e-6:
            raise ValueError("stake exceeds per-match exposure limit")

    def place_bet(
        self,
        date: str,
        match: str,
        bet_type: str,
        odds: float,
        model_prob: float,
        stake: float,
        confidence: str = "low",
        market: str = "1X2",
        persist: bool = False,
        notes: str = "",
        legs: Optional[List[Dict[str, Any]]] = None,
        book_snapshot: Optional[Dict[str, Any]] = None,
        decision_snapshot: Optional[Dict[str, Any]] = None,
        source_snapshot_hash: str = "",
        strategy_version: str = "v5",
        imported: bool = False,
        source_type: str = "system",
        import_batch_id: str = "",
        import_reason: str = "",
        allow_bypass: bool = False,
    ) -> Bet:
        self._validate_bet_inputs(
            date=date,
            match=match,
            bet_type=bet_type,
            odds=odds,
            model_prob=model_prob,
            stake=stake,
            confidence=confidence,
            market=market,
            persist=persist,
            allow_bypass=allow_bypass,
        )
        normalized_match = self._normalize_match_name(match)
        edge_pct = self.edge(model_prob, odds)
        kf = self.kelly_full(model_prob, odds)
        actual_kelly_frac = stake / (self.current_capital * kf) if kf > 0 else 0.0
        book_snapshot_payload = dict(book_snapshot or {})
        decision_snapshot_payload = dict(decision_snapshot or {})
        normalized_legs = self._normalize_legs(legs or [])
        manual_settlement_required = bool(market == "parlay" or bet_type.startswith("parlay"))

        if not source_snapshot_hash and book_snapshot_payload:
            import hashlib

            try:
                raw = json.dumps(book_snapshot_payload, sort_keys=True, ensure_ascii=False)
                source_snapshot_hash = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]
            except TypeError:
                source_snapshot_hash = ""

        bet = Bet(
            date=date,
            match=normalized_match,
            raw_match_key=match,
            bet_type=bet_type,
            odds=odds,
            stake=stake,
            model_prob=model_prob,
            kelly_fraction=actual_kelly_frac,
            edge=edge_pct,
            confidence=confidence,
            market=market,
            placed_at=datetime.now().isoformat(timespec="seconds"),
            notes=notes,
            legs=normalized_legs,
            book_snapshot=book_snapshot_payload,
            decision_snapshot=decision_snapshot_payload,
            source_snapshot_hash=source_snapshot_hash,
            strategy_version=strategy_version or "v5",
            manual_settlement_required=manual_settlement_required,
            imported=imported,
            source_type=source_type or "system",
            import_batch_id=import_batch_id or "",
            import_reason=import_reason or "",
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

    def record_historical_import(
        self,
        *,
        date: str,
        match: str,
        bet_type: str,
        odds: float,
        model_prob: float,
        stake: float,
        confidence: str = "low",
        market: str = "1X2",
        notes: str = "",
        legs: Optional[List[Dict[str, Any]]] = None,
        book_snapshot: Optional[Dict[str, Any]] = None,
        decision_snapshot: Optional[Dict[str, Any]] = None,
        source_snapshot_hash: str = "",
        strategy_version: str = "v5",
        reason: str = "",
        import_batch_id: str = "",
    ) -> Bet:
        if not reason:
            raise ValueError("record_historical_import requires a reason")
        bet = self.place_bet(
            date=date,
            match=match,
            bet_type=bet_type,
            odds=odds,
            model_prob=model_prob,
            stake=stake,
            confidence=confidence,
            market=market,
            persist=False,
            notes=(notes + f"\n[historical-import] {reason}").strip(),
            legs=legs,
            book_snapshot=book_snapshot,
            decision_snapshot=decision_snapshot,
            source_snapshot_hash=source_snapshot_hash,
            strategy_version=strategy_version,
            imported=True,
            source_type="historical_import",
            import_batch_id=import_batch_id,
            import_reason=reason,
            allow_bypass=True,
        )
        self.history.append(bet)
        self.save()
        return bet

    def record_live_external_bet(
        self,
        *,
        date: str,
        match: str,
        bet_type: str,
        odds: float,
        model_prob: float,
        stake: float,
        confidence: str = "low",
        market: str = "1X2",
        notes: str = "",
        legs: Optional[List[Dict[str, Any]]] = None,
        book_snapshot: Optional[Dict[str, Any]] = None,
        decision_snapshot: Optional[Dict[str, Any]] = None,
        source_snapshot_hash: str = "",
        strategy_version: str = "v5",
        reason: str = "",
    ) -> Bet:
        if not reason:
            raise ValueError("record_live_external_bet requires a reason")
        return self.place_bet(
            date=date,
            match=match,
            bet_type=bet_type,
            odds=odds,
            model_prob=model_prob,
            stake=stake,
            confidence=confidence,
            market=market,
            persist=True,
            notes=(notes + f"\n[live-external] {reason}").strip(),
            legs=legs,
            book_snapshot=book_snapshot,
            decision_snapshot=decision_snapshot,
            source_snapshot_hash=source_snapshot_hash,
            strategy_version=strategy_version,
            imported=False,
            source_type="live_external",
            import_reason=reason,
        )

    def update_review_snapshot(self, bet: Bet, snapshot: Dict[str, Any], persist: bool = True) -> None:
        bet.review_snapshot = dict(snapshot or {})
        if persist:
            if not any(existing is bet for existing in self.history):
                self.history.append(bet)
            self.save()

    def update_decision_snapshot(self, bet: Bet, snapshot: Dict[str, Any], persist: bool = True) -> None:
        bet.decision_snapshot = dict(snapshot or {})
        if persist:
            if not any(existing is bet for existing in self.history):
                self.history.append(bet)
            self.save()

    def settle_bet(self, bet: Bet, result: str) -> None:
        if bet.result is not None:
            raise ValueError(f"Bet {bet.bet_id or bet.match} is already settled as {bet.result}.")
        settlement = {
            "win": lambda: bet.stake * (bet.odds - 1.0),
            "half_win": lambda: bet.stake * (bet.odds - 1.0) / 2.0,
            "loss": lambda: -bet.stake,
            "half_loss": lambda: -bet.stake / 2.0,
            "push": lambda: 0.0,
        }
        if result not in settlement:
            raise ValueError("Unknown result: use win/loss/half_win/half_loss/push.")

        bet.result = result
        bet.profit = settlement[result]()
        self.current_capital += bet.profit
        self._equity_curve.append(self.current_capital)
        bet.settled_at = datetime.now().isoformat(timespec="seconds")

        if result in ("loss", "half_loss"):
            self._consecutive_losses += 1
        elif result != "push":
            self._consecutive_losses = 0

        if not any(existing is bet for existing in self.history):
            self.history.append(bet)
        self.save()

    # ------------------------------------------------------------------
    # Statistics
    # ------------------------------------------------------------------

    def stats(self) -> BankrollStats:
        settled = self.settled_bets
        pending = self.pending_bets
        wins = [bet for bet in settled if bet.result == "win"]
        losses = [bet for bet in settled if bet.result == "loss"]
        pending_stake = sum(bet.stake for bet in pending)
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
                wins=0,
                losses=0,
                pushes=0,
                half_wins=0,
                half_losses=0,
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

        total_staked = sum(bet.stake for bet in settled)
        total_profit = sum(bet.profit for bet in settled if bet.profit is not None)
        gross_profit = sum(bet.profit for bet in settled if bet.profit and bet.profit > 0)
        gross_loss = abs(sum(bet.profit for bet in settled if bet.profit and bet.profit < 0)) or 0

        by_conf: Dict[str, dict] = {}
        for conf in ("high", "medium", "low"):
            conf_bets = [bet for bet in settled if bet.confidence == conf]
            if not conf_bets:
                continue
            conf_wins = sum(1 for bet in conf_bets if bet.result == "win")
            conf_profit = sum(bet.profit for bet in conf_bets if bet.profit is not None)
            by_conf[conf] = {
                "bets": len(conf_bets),
                "wins": conf_wins,
                "win_rate": conf_wins / len(conf_bets),
                "profit": conf_profit,
                "roi": conf_profit / sum(bet.stake for bet in conf_bets) if conf_bets else 0.0,
            }

        returns = [bet.profit / bet.stake for bet in settled if bet.profit is not None and bet.stake > 0]
        if len(returns) >= 2:
            mean_ret = sum(returns) / len(returns)
            var = sum((r - mean_ret) ** 2 for r in returns) / (len(returns) - 1)
            std_ret = math.sqrt(var) if var > 0 else 0.01
            sharpe = mean_ret / std_ret * math.sqrt(len(settled))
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
            pushes=sum(1 for bet in settled if bet.result == "push"),
            half_wins=sum(1 for bet in settled if bet.result == "half_win"),
            half_losses=sum(1 for bet in settled if bet.result == "half_loss"),
            win_rate=len(wins) / len(settled) if settled else 0.0,
            total_staked=total_staked,
            pending_stake=pending_stake,
            total_exposure=total_exposure,
            available_for_daily=available_for_daily,
            peak_capital=self.peak_capital,
            current_drawdown=self.current_drawdown,
            max_drawdown=self._max_drawdown(),
            sharpe_ratio=sharpe,
            profit_factor=gross_profit / gross_loss if gross_loss > 0 else float("inf"),
            avg_edge=sum(bet.edge for bet in settled) / len(settled) if settled else 0.0,
            avg_odds=sum(bet.odds for bet in settled) / len(settled) if settled else 0.0,
            by_confidence=by_conf,
            equity_curve=self._equity_curve.copy(),
        )

    def _max_drawdown(self) -> float:
        if len(self._equity_curve) < 2:
            return 0.0
        peak = self._equity_curve[0]
        max_dd = 0.0
        for value in self._equity_curve:
            if value > peak:
                peak = value
            dd = (peak - value) / peak if peak > 0 else 0.0
            max_dd = max(max_dd, dd)
        return max_dd

    def summary(self) -> str:
        stats = self.stats()
        return (
            f"${self.current_capital:.0f} ({stats.growth:+.1%}) | "
            f"{self.drawdown_mode} | {stats.total_bets} settled/{stats.pending} pending "
            f"({stats.win_rate:.0%} WR) | DD: {stats.current_drawdown:.1%} | Sharpe: {stats.sharpe_ratio:.2f}"
        )

    def _make_bet_id(self, bet: Bet, index: int) -> str:
        import hashlib

        raw = f"{bet.date}|{bet.match}|{bet.bet_type}|{bet.market}|{bet.odds}|{bet.stake}|{index}"
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:10]


def main() -> None:
    bankroll = Bankroll(initial_capital=1000)
    print(bankroll.summary())


if __name__ == "__main__":
    main()
