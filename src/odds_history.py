"""
Odds History & Line Movement Tracker v1
========================================
Records every odds fetch with timestamp, enabling:
  - Opening → Current → Closing odds detection
  - True CLV (Closing Line Value) calculation
  - Steam move detection (rapid line shifts = sharp money)
  - Market regime classification from actual data

This was the #1 missing feature identified in system audit.
"""

from __future__ import annotations

import json
import os
import hashlib
from datetime import datetime, timezone
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


# ---------------------------------------------------------------------------
# Data Classes
# ---------------------------------------------------------------------------

@dataclass
class OddsPoint:
    """A single odds reading for one market at one timestamp."""
    timestamp: str          # ISO 8601
    match_key: str          # "Home vs Away"
    market: str             # "spf" / "rspf"
    odds_home: Optional[float]
    odds_draw: Optional[float]
    odds_away: Optional[float]
    goal: int = 0           # handicap for RSPF


@dataclass
class LineMovement:
    """Analyzed line movement between two snapshots."""
    match_key: str
    market: str
    earliest_ts: str
    latest_ts: str
    num_snapshots: int
    hours_span: float

    # Opening vs current
    open_home: Optional[float]
    open_draw: Optional[float]
    open_away: Optional[float]
    current_home: Optional[float]
    current_draw: Optional[float]
    current_away: Optional[float]

    # Movement (absolute change in odds)
    home_move: float
    draw_move: float
    away_move: float

    # Direction: -1 = shortening (more likely), +1 = lengthening (less likely)
    home_direction: int
    draw_direction: int
    away_direction: int

    # CLV sign: positive = moved in our favor if we bet this direction
    # "If we bet home and odds shortened → positive CLV" means market agreed
    home_clv_sign: float    # + means odds moved favorably for home bettors
    draw_clv_sign: float
    away_clv_sign: float

    # Steam detection: large moves in short time
    is_steam: bool = False
    steam_direction: str = ''       # 'home', 'draw', 'away', ''

    @property
    def significant_move(self) -> bool:
        return max(abs(self.home_move), abs(self.draw_move),
                   abs(self.away_move)) >= 0.05

    @property
    def summary(self) -> str:
        parts = [f"{self.match_key} [{self.market}]"]
        parts.append(f"{self.num_snapshots} snaps over {self.hours_span:.1f}h")
        if self.home_move:
            parts.append(f"H:{self.home_move:+.2f}")
        if self.draw_move:
            parts.append(f"D:{self.draw_move:+.2f}")
        if self.away_move:
            parts.append(f"A:{self.away_move:+.2f}")
        if self.is_steam:
            parts.append(f"⚡STEAM:{self.steam_direction}")
        return " ".join(parts)


# ---------------------------------------------------------------------------
# Odds History Tracker
# ---------------------------------------------------------------------------

class OddsTracker:
    """Records and analyzes odds movement over time."""

    HISTORY_PATH = "data/live/odds_history.json"
    MIN_SNAPSHOTS_FOR_OPEN = 2

    # Steam move: odds change >= this in <= this many hours
    STEAM_THRESHOLD = 0.08       # 8% odds change
    STEAM_HOURS = 4.0            # within 4 hours

    def __init__(self, history_path: str = HISTORY_PATH):
        self.history_path = history_path
        self.snapshots: List[OddsPoint] = []
        self._load()

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------

    def _load(self):
        if not os.path.exists(self.history_path):
            self.snapshots = []
            return
        try:
            with open(self.history_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            self.snapshots = []
            for s in data.get("snapshots", []):
                self.snapshots.append(OddsPoint(
                    timestamp=s["timestamp"],
                    match_key=s["match_key"],
                    market=s.get("market", "spf"),
                    odds_home=s.get("odds_home"),
                    odds_draw=s.get("odds_draw"),
                    odds_away=s.get("odds_away"),
                    goal=s.get("goal", 0),
                ))
        except (json.JSONDecodeError, OSError, KeyError) as e:
            print(f"⚠️  Odds history load error: {e}. Starting fresh.")
            self.snapshots = []

    def _save(self):
        os.makedirs(os.path.dirname(self.history_path), exist_ok=True)
        data = {
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "snapshot_count": len(self.snapshots),
            "snapshots": [
                {
                    "timestamp": s.timestamp,
                    "match_key": s.match_key,
                    "market": s.market,
                    "odds_home": s.odds_home,
                    "odds_draw": s.odds_draw,
                    "odds_away": s.odds_away,
                    "goal": s.goal,
                }
                for s in self.snapshots
            ],
        }
        with open(self.history_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)

    # ------------------------------------------------------------------
    # Recording
    # ------------------------------------------------------------------

    def record_snapshot(self, match_key: str, market: str,
                        odds_home: Optional[float],
                        odds_draw: Optional[float],
                        odds_away: Optional[float],
                        goal: int = 0,
                        timestamp: Optional[str] = None):
        """Record a single odds reading for one match and market."""
        ts = timestamp or datetime.now(timezone.utc).isoformat()
        point = OddsPoint(
            timestamp=ts,
            match_key=match_key,
            market=market,
            odds_home=odds_home,
            odds_draw=odds_draw,
            odds_away=odds_away,
            goal=goal,
        )
        self.snapshots.append(point)
        self._save()

    def record_batch(self, matches: List, timestamp: Optional[str] = None):
        """Record SPF and RSPF odds for all live matches at once.

        Args:
            matches: List of LiveMatch objects (from live_api.py)
        """
        ts = timestamp or datetime.now(timezone.utc).isoformat()
        recorded = 0
        for m in matches:
            match_key = m.match_name if hasattr(m, 'match_name') else f"{m.home} vs {m.away}"

            # Record SPF if available
            spf = getattr(m, 'spf_odds', None)
            if spf and spf.get('home'):
                self.record_snapshot(match_key, "spf",
                                    spf.get('home'), spf.get('draw'), spf.get('away'),
                                    goal=getattr(m, 'goal', 0), timestamp=ts)
                recorded += 1

            # Record RSPF if available
            rspf = getattr(m, 'rspf_odds', None)
            if rspf and rspf.get('home'):
                self.record_snapshot(match_key, "rspf",
                                    rspf.get('home'), rspf.get('draw'), rspf.get('away'),
                                    goal=getattr(m, 'goal', 0), timestamp=ts)
                recorded += 1
        return recorded

    # ------------------------------------------------------------------
    # Querying
    # ------------------------------------------------------------------

    def get_snapshots(self, match_key: str, market: str = "spf") -> List[OddsPoint]:
        """Get all snapshots for a specific match and market, sorted by time."""
        return sorted(
            [s for s in self.snapshots
             if s.match_key == match_key and s.market == market],
            key=lambda s: s.timestamp,
        )

    def get_latest_snapshot(self, match_key: str, market: str = "spf") -> Optional[OddsPoint]:
        snaps = self.get_snapshots(match_key, market)
        return snaps[-1] if snaps else None

    def get_opening_odds(self, match_key: str, market: str = "spf") -> Optional[OddsPoint]:
        """First recorded odds = opening odds."""
        snaps = self.get_snapshots(match_key, market)
        if len(snaps) >= self.MIN_SNAPSHOTS_FOR_OPEN:
            return snaps[0]
        return None

    def get_current_odds(self, match_key: str, market: str = "spf") -> Optional[OddsPoint]:
        """Most recent recorded odds = current odds."""
        return self.get_latest_snapshot(match_key, market)

    def get_close_odds(self, match_key: str, market: str = "spf") -> Optional[OddsPoint]:
        """Last odds before match start = closing odds."""
        snaps = self.get_snapshots(match_key, market)
        if snaps:
            return snaps[-1]
        return None

    # ------------------------------------------------------------------
    # Analysis
    # ------------------------------------------------------------------

    def analyze_movement(self, match_key: str, market: str = "spf") -> Optional[LineMovement]:
        """Analyze line movement from first to latest snapshot."""
        snaps = self.get_snapshots(match_key, market)
        if len(snaps) < self.MIN_SNAPSHOTS_FOR_OPEN:
            return None

        first = snaps[0]
        last = snaps[-1]

        # Compute hours span
        try:
            t0 = datetime.fromisoformat(first.timestamp)
            t1 = datetime.fromisoformat(last.timestamp)
            hours = (t1 - t0).total_seconds() / 3600.0
        except (ValueError, TypeError):
            hours = 0.0

        home_move = (last.odds_home or 0) - (first.odds_home or 0) if first.odds_home and last.odds_home else 0.0
        draw_move = (last.odds_draw or 0) - (first.odds_draw or 0) if first.odds_draw and last.odds_draw else 0.0
        away_move = (last.odds_away or 0) - (first.odds_away or 0) if first.odds_away and last.odds_away else 0.0

        home_dir = -1 if home_move < -0.01 else (1 if home_move > 0.01 else 0)
        draw_dir = -1 if draw_move < -0.01 else (1 if draw_move > 0.01 else 0)
        away_dir = -1 if away_move < -0.01 else (1 if away_move > 0.01 else 0)

        # CLV sign: if odds shortened (moved toward lower price = higher prob),
        # that direction was "right" and bettors on that side had positive CLV.
        home_clv = -home_move
        draw_clv = -draw_move
        away_clv = -away_move

        # Steam detection
        is_steam = False
        steam_dir = ''
        if hours > 0 and hours <= self.STEAM_HOURS:
            for direction, move in [('home', abs(home_move)), ('draw', abs(draw_move)),
                                     ('away', abs(away_move))]:
                if move >= self.STEAM_THRESHOLD:
                    is_steam = True
                    steam_dir = direction
                    break

        return LineMovement(
            match_key=match_key,
            market=market,
            earliest_ts=first.timestamp,
            latest_ts=last.timestamp,
            num_snapshots=len(snaps),
            hours_span=hours,
            open_home=first.odds_home,
            open_draw=first.odds_draw,
            open_away=first.odds_away,
            current_home=last.odds_home,
            current_draw=last.odds_draw,
            current_away=last.odds_away,
            home_move=home_move,
            draw_move=draw_move,
            away_move=away_move,
            home_direction=home_dir,
            draw_direction=draw_dir,
            away_direction=away_dir,
            home_clv_sign=home_clv,
            draw_clv_sign=draw_clv,
            away_clv_sign=away_clv,
            is_steam=is_steam,
            steam_direction=steam_dir,
        )

    def compute_clv(self, match_key: str, market: str, bet_type: str,
                    bet_odds: float) -> Optional[float]:
        """Compute Closing Line Value for a specific bet.

        CLV = (odds_bet - odds_close) / odds_bet  [positive = bet at better price]
        OR more standardly: CLV = odds_bet / odds_close - 1

        Returns CLV as a fraction (e.g., 0.03 = 3% better than closing).
        """
        close = self.get_close_odds(match_key, market)
        if not close:
            return None

        # Map bet_type to the corresponding closing odds
        if bet_type in ('home', 'rspf_home', 'over'):
            close_odds = close.odds_home
        elif bet_type in ('draw', 'rspf_draw'):
            close_odds = close.odds_draw
        elif bet_type in ('away', 'rspf_away', 'under'):
            close_odds = close.odds_away
        else:
            # For parlays, use the primary leg
            close_odds = close.odds_home

        if not close_odds or close_odds <= 0:
            return None

        # Positive CLV = we got better odds than closing → value
        return (bet_odds / close_odds) - 1.0

    def build_book_snapshot(self, match_key: str, market: str = "spf") -> Dict:
        """Build a book_snapshot dict for Bet v4 persistence.

        This populates the previously-empty book_snapshot field with
        real opening/current odds data.
        """
        opening = self.get_opening_odds(match_key, market)
        current = self.get_current_odds(match_key, market)
        movement = self.analyze_movement(match_key, market)

        snapshot = {
            "market": market,
            "open_odds": None,
            "current_odds": None,
            "close_odds": None,
            "line_movement": None,
            "is_steam": False,
            "steam_direction": "",
        }

        if opening and opening.odds_home:
            snapshot["open_odds"] = {
                "home": opening.odds_home,
                "draw": opening.odds_draw,
                "away": opening.odds_away,
            }
        if current and current.odds_home:
            snapshot["current_odds"] = {
                "home": current.odds_home,
                "draw": current.odds_draw,
                "away": current.odds_away,
            }
        if movement:
            snapshot["line_movement"] = {
                "home_move": movement.home_move,
                "draw_move": movement.draw_move,
                "away_move": movement.away_move,
                "hours_span": movement.hours_span,
                "num_snapshots": movement.num_snapshots,
            }
            snapshot["is_steam"] = movement.is_steam
            snapshot["steam_direction"] = movement.steam_direction

        return snapshot

    def get_all_movements(self, market: str = "spf") -> List[LineMovement]:
        """Get line movement analysis for all tracked matches."""
        match_keys = set(s.match_key for s in self.snapshots if s.market == market)
        movements = []
        for key in sorted(match_keys):
            m = self.analyze_movement(key, market)
            if m:
                movements.append(m)
        return movements

    # ------------------------------------------------------------------
    # Reporting
    # ------------------------------------------------------------------

    def report(self, market: str = "spf") -> str:
        """Generate a human-readable odds movement report."""
        movements = self.get_all_movements(market)
        if not movements:
            return "No odds movement data available yet (need ≥2 snapshots per match)."

        lines = [
            "=" * 80,
            f" ODDS MOVEMENT REPORT — {market.upper()}",
            f" {len(movements)} matches tracked | {len(self.snapshots)} total snapshots",
            "=" * 80,
        ]

        steam_moves = [m for m in movements if m.is_steam]
        sig_moves = [m for m in movements if m.significant_move and not m.is_steam]
        stable_moves = [m for m in movements if not m.significant_move]

        if steam_moves:
            lines.append("\n ⚡ STEAM MOVES (Sharp Money Detected):")
            for m in steam_moves:
                lines.append(f"   {m.summary}")

        if sig_moves:
            lines.append("\n 📊 SIGNIFICANT MOVEMENT:")
            for m in sig_moves:
                lines.append(f"   {m.summary}")

        if stable_moves:
            lines.append(f"\n 📏 STABLE ({len(stable_moves)} matches):")
            for m in stable_moves[:5]:
                lines.append(f"   {m.summary}")
            if len(stable_moves) > 5:
                lines.append(f"   ... and {len(stable_moves) - 5} more")

        # Summary stats
        total = len(movements)
        lines.append(f"\n 📈 Summary: {len(steam_moves)} steam | "
                     f"{len(sig_moves)} significant | "
                     f"{len(stable_moves)} stable (of {total} total)")

        return "\n".join(lines)
