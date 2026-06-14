"""
Live Data Pipeline v1 — Odds Scraping, Result Fetching, Auto-Updates
========================================================================
Handles all external data acquisition for the World Cup betting system.

Features:
  - 竞彩官网 (sporttery.cn) odds scraper
  - Odds movement tracker (detect sharp money)
  - Match result auto-fetch
  - ELO auto-update after each match
  - Manual odds entry fallback
  - Data validation and backup

Data sources:
  - 中国体育彩票竞彩足球: https://www.sporttery.cn/jc/zq/
  - 500.com (backup): https://odds.500.com/fenxi/shuju-1234567.shtml
  - FlashScore API (backup)

Usage:
  python src/datapipeline.py --update-odds     # Fetch latest odds
  python src/datapipeline.py --update-results   # Fetch match results
  python src/datapipeline.py --track           # Track odds movement
  python src/datapipeline.py --auto            # Full auto-update cycle
"""

import json
import os
import sys
import io
import time
import hashlib
from datetime import datetime, date, timedelta
from typing import Dict, List, Optional, Tuple
from dataclasses import dataclass, field
from collections import defaultdict

# Fix Windows GBK encoding
if not isinstance(sys.stdout, io.TextIOWrapper):
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))
from predictor import PoissonPredictor
from live_api import fetch_live_results, CN_TO_EN


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------

@dataclass
class OddsSnapshot:
    """A single odds reading at a point in time."""
    timestamp: str
    match_key: str              # "home vs away"
    odds_home: float
    odds_draw: float
    odds_away: float
    source: str = 'manual'      # 'sporttery', '500com', 'manual'


@dataclass
class OddsMovement:
    """Tracked odds movement for a match."""
    match_key: str
    first_seen: str
    last_seen: str
    snapshots: List[OddsSnapshot] = field(default_factory=list)

    @property
    def home_moved(self) -> float:
        if len(self.snapshots) < 2:
            return 0.0
        return self.snapshots[-1].odds_home - self.snapshots[0].odds_home

    @property
    def away_moved(self) -> float:
        if len(self.snapshots) < 2:
            return 0.0
        return self.snapshots[-1].odds_away - self.snapshots[0].odds_away

    @property
    def draw_moved(self) -> float:
        if len(self.snapshots) < 2:
            return 0.0
        return self.snapshots[-1].odds_draw - self.snapshots[0].odds_draw

    @property
    def sharp_signal(self) -> str:
        """
        Detect sharp money movement.
        - Home odds DROP + Away odds RISE → sharp money on home
        - Home odds RISE + Away odds DROP → sharp money on away
        - Draw odds DROP significantly → sharp money on draw
        """
        if abs(self.home_moved) < 0.03 and abs(self.away_moved) < 0.03:
            return 'neutral'

        if self.home_moved < -0.05 and self.away_moved > 0.05:
            return 'sharp_on_home'
        elif self.away_moved < -0.05 and self.home_moved > 0.05:
            return 'sharp_on_away'
        elif self.draw_moved < -0.08:
            return 'sharp_on_draw'

        return 'weak_signal'


# ---------------------------------------------------------------------------
# Odds Fetcher
# ---------------------------------------------------------------------------

class OddsFetcher:
    """
    Fetch and manage live odds from multiple sources.

    Priority: sporttery.cn > 500.com > manual entry
    """

    SPORTTERY_URL = 'https://www.sporttery.cn/jc/zq/'
    ODDS_500_URL = 'https://odds.500.com/fenxi/'

    def __init__(self, matches_path: str = 'data/matches.json',
                 history_path: str = 'data/live/odds_history.json'):
        self.matches_path = matches_path
        self.history_path = history_path
        self.odds_history: Dict[str, OddsMovement] = {}
        self._load_history()

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------

    def _load_history(self):
        """Load previous odds snapshots."""
        os.makedirs(os.path.dirname(self.history_path), exist_ok=True)
        if os.path.exists(self.history_path):
            try:
                with open(self.history_path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                for key, movement_data in data.items():
                    snapshots = [OddsSnapshot(**s) for s in movement_data.get('snapshots', [])]
                    self.odds_history[key] = OddsMovement(
                        match_key=key,
                        first_seen=movement_data.get('first_seen', ''),
                        last_seen=movement_data.get('last_seen', ''),
                        snapshots=snapshots,
                    )
            except (json.JSONDecodeError, KeyError):
                pass

    def _save_history(self):
        """Persist odds history."""
        os.makedirs(os.path.dirname(self.history_path), exist_ok=True)
        data = {}
        for key, movement in self.odds_history.items():
            data[key] = {
                'match_key': movement.match_key,
                'first_seen': movement.first_seen,
                'last_seen': movement.last_seen,
                'snapshots': [s.__dict__ for s in movement.snapshots],
            }
        with open(self.history_path, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2, ensure_ascii=False)

    # ------------------------------------------------------------------
    # Fetching
    # ------------------------------------------------------------------

    def fetch_sporttery(self, date_str: str = None) -> List[Dict]:
        """
        Attempt to fetch odds from 竞彩官网.

        NOTE: sporttery.cn uses JavaScript rendering. In practice you need
        either selenium/playwright or reverse-engineer their API.
        This is a scaffold — replace with actual scraping logic.
        """
        if date_str is None:
            date_str = date.today().isoformat()

        print(f"⚠️  sporttery.cn scraping requires JavaScript rendering.")
        print(f"   Recommended approach:")
        print(f"   1. Use selenium/playwright to load the page")
        print(f"   2. Extract odds from the rendered table")
        print(f"   3. Or use their internal API endpoint")
        print(f"   For now, use --manual to enter odds manually.")
        return []

    def fetch_500com(self, date_str: str = None) -> List[Dict]:
        """
        Attempt to fetch from 500.com.

        NOTE: 500.com also has anti-scraping measures.
        This is a scaffold.
        """
        print(f"⚠️  500.com scraping requires circumventing anti-bot measures.")
        print(f"   Consider using their mobile API or a third-party odds provider.")
        return []

    def manual_entry(self) -> List[Dict]:
        """Interactive manual odds entry for a match."""
        print("\n📝 Manual Odds Entry")
        print("   Enter odds for each match (or 'q' to quit)")
        print()

        entries = []
        while True:
            match_str = input("   Match (home vs away): ").strip()
            if match_str.lower() == 'q':
                break

            try:
                odds_home = float(input(f"   {match_str.split(' vs ')[0]} odds: "))
                odds_draw = float(input(f"   Draw odds: "))
                odds_away = float(input(f"   {match_str.split(' vs ')[1] if ' vs ' in match_str else 'away'} odds: "))
            except ValueError:
                print("   ❌ Invalid odds, try again")
                continue

            entries.append({
                'match': match_str,
                'odds': {'home': odds_home, 'draw': odds_draw, 'away': odds_away},
                'timestamp': datetime.now().isoformat(),
            })

            print(f"   ✅ {match_str}: H={odds_home:.2f} D={odds_draw:.2f} A={odds_away:.2f}")

        return entries

    # ------------------------------------------------------------------
    # Odds update
    # ------------------------------------------------------------------

    def update_matches(self, new_odds: List[Dict]):
        """Update matches.json with new odds and track movement."""
        with open(self.matches_path, 'r', encoding='utf-8') as f:
            data = json.load(f)

        timestamp = datetime.now().isoformat()
        updated = 0

        for entry in new_odds:
            match_key = entry['match']
            new_odds_data = entry['odds']

            # Find match in data
            for match in data['matches']:
                match_name = f"{match['home']} vs {match['away']}"
                if match_name.lower() == match_key.lower():
                    old_odds = match['odds'].copy()

                    # Track movement
                    snapshot = OddsSnapshot(
                        timestamp=timestamp,
                        match_key=match_name,
                        odds_home=new_odds_data['home'],
                        odds_draw=new_odds_data['draw'],
                        odds_away=new_odds_data['away'],
                        source=entry.get('source', 'manual'),
                    )

                    if match_name not in self.odds_history:
                        self.odds_history[match_name] = OddsMovement(
                            match_key=match_name,
                            first_seen=timestamp,
                            last_seen=timestamp,
                        )

                    movement = self.odds_history[match_name]
                    movement.snapshots.append(snapshot)
                    movement.last_seen = timestamp

                    # Update odds
                    match['odds'] = new_odds_data
                    updated += 1

                    # Detect significant movement
                    signal = movement.sharp_signal
                    if signal != 'neutral' and len(movement.snapshots) >= 3:
                        home_delta = new_odds_data['home'] - old_odds['home']
                        print(f"  📊 {match_name}: {signal} "
                              f"(home: {old_odds['home']:.2f}→{new_odds_data['home']:.2f})")

                    break

        # Save
        with open(self.matches_path, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2, ensure_ascii=False)

        self._save_history()
        print(f"\n✅ Updated {updated} match(es). Odds history saved.")

    # ------------------------------------------------------------------
    # Analysis
    # ------------------------------------------------------------------

    def get_movement_summary(self) -> str:
        """Generate odds movement summary."""
        if not self.odds_history:
            return "No odds history available. Run --update-odds first."

        lines = ["=" * 65, "  ODDS MOVEMENT ANALYSIS", "=" * 65]

        for key, movement in sorted(self.odds_history.items()):
            if len(movement.snapshots) < 2:
                continue

            n = len(movement.snapshots)
            first = movement.snapshots[0]
            last = movement.snapshots[-1]
            signal = movement.sharp_signal

            signal_emoji = {
                'sharp_on_home': '🏠', 'sharp_on_away': '✈️',
                'sharp_on_draw': '🤝', 'neutral': '➡️', 'weak_signal': '📡',
            }.get(signal, '❓')

            lines.append(
                f"\n  {signal_emoji} {key} ({n} readings, {signal})"
            )
            lines.append(
                f"    H: {first.odds_home:.2f} → {last.odds_home:.2f} "
                f"({last.odds_home - first.odds_home:+.2f})"
            )
            lines.append(
                f"    D: {first.odds_draw:.2f} → {last.odds_draw:.2f} "
                f"({last.odds_draw - first.odds_draw:+.2f})"
            )
            lines.append(
                f"    A: {first.odds_away:.2f} → {last.odds_away:.2f} "
                f"({last.odds_away - first.odds_away:+.2f})"
            )

        lines.append("\n" + "=" * 65)
        return '\n'.join(lines)


# ---------------------------------------------------------------------------
# Result Tracker
# ---------------------------------------------------------------------------

class ResultTracker:
    """Track match results and auto-update ELO ratings."""

    def __init__(self, predictor: PoissonPredictor = None,
                 matches_path: str = 'data/matches.json',
                 teams_path: str = 'data/teams.json'):
        self.predictor = predictor or PoissonPredictor()
        self.matches_path = matches_path
        self.teams_path = teams_path

    def record_result(self, home: str, away: str, score_home: int, score_away: int,
                      date_str: str = None):
        """
        Record a match result and update ELOs.
        """
        result = 'home' if score_home > score_away else 'away' if score_away > score_home else 'draw'

        print(f"  ⚽ {home} {score_home}-{score_away} {away} ({result})")

        # Update ELO
        self.predictor.update_elo(home, away, result, neutral_venue=True, k_factor=20)

        # Save updated ELOs
        self._save_teams()

        # Update match record
        self._update_match_record(home, away, score_home, score_away, date_str)

    def fetch_api_results(self) -> List[Dict]:
        """
        Fetch completed match results from the 竞彩 API (GetMatchsResult)
        and return a list of result dicts ready for settle/ELO update.
        """
        results = fetch_live_results()
        out = []
        for r in results:
            out.append({
                'home': r.home,
                'away': r.away,
                'home_chs': r.home_chs,
                'away_chs': r.away_chs,
                'score_home': r.home_score,
                'score_away': r.away_score,
                'half_home': r.home_half_score,
                'half_away': r.away_half_score,
                'spf_result': r.spf_result,
                'spf_sp': r.spf_sp,
                'rqspf_result': r.rqspf_result,
                'rqspf_sp': r.rqspf_sp,
                'date': r.match_time[:10] if r.match_time else '',
                'finished_at': r.finished_at,
            })
        return out

    def batch_settle_from_api(self):
        """Fetch results from API, record each, and update ELOs."""
        print("📡 Fetching results from 竞彩 API...")
        results = self.fetch_api_results()
        if not results:
            print("  No finished matches returned by API.")
            return

        print(f"  Found {len(results)} finished match(es):")
        for r in results:
            self.record_result(
                r['home'], r['away'],
                r['score_home'], r['score_away'],
                r.get('date'),
            )
            print(f"    SPF: {r['spf_result']} @{r['spf_sp']:.2f} | "
                  f"RQSPF: {r['rqspf_result']} @{r['rqspf_sp']:.2f} | "
                  f"BF: {r['score_home']}-{r['score_away']}")
        print(f"\n  ✅ {len(results)} result(s) recorded, ELOs updated.")

    def batch_settle(self, results: List[Dict]):
        """Settle multiple matches at once."""
        for r in results:
            self.record_result(
                r['home'], r['away'],
                r['score_home'], r['score_away'],
                r.get('date'),
            )

    def _save_teams(self):
        """Save updated ELO ratings back to teams.json."""
        with open(self.teams_path, 'r', encoding='utf-8') as f:
            data = json.load(f)

        for name in data['teams']:
            # The predictor's internal teams dict has updated ELOs
            if name in self.predictor.teams:
                data['teams'][name]['elo'] = round(self.predictor.teams[name]['elo'], 1)

        # Backup
        backup_path = self.teams_path.replace('.json', f'_backup_{date.today().isoformat()}.json')
        import shutil
        shutil.copy(self.teams_path, backup_path)

        with open(self.teams_path, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2, ensure_ascii=False)

        print(f"  💾 ELOs saved. Backup: {backup_path}")

    def _update_match_record(self, home: str, away: str,
                             score_home: int, score_away: int, date_str: str = None):
        """Add result to match record."""
        # Read current matches
        with open(self.matches_path, 'r', encoding='utf-8') as f:
            data = json.load(f)

        for match in data['matches']:
            if match['home'] == home and match['away'] == away:
                match['result'] = {
                    'score_home': score_home,
                    'score_away': score_away,
                    'settled': datetime.now().isoformat(),
                }
                break

        with open(self.matches_path, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2, ensure_ascii=False)

        # Could also save to a separate results file
        results_path = 'data/results.json'
        results = []
        if os.path.exists(results_path):
            with open(results_path, 'r', encoding='utf-8') as f:
                results = json.load(f)

        results.append({
            'date': date_str or date.today().isoformat(),
            'home': home,
            'away': away,
            'score_home': score_home,
            'score_away': score_away,
            'settled_at': datetime.now().isoformat(),
        })

        with open(results_path, 'w', encoding='utf-8') as f:
            json.dump(results, f, indent=2, ensure_ascii=False)


# ---------------------------------------------------------------------------
# Auto-Update Cycle
# ---------------------------------------------------------------------------

def auto_update_cycle():
    """Run a full auto-update cycle."""
    print("=" * 65)
    print("  AUTO-UPDATE CYCLE")
    print(f"  {datetime.now().isoformat()}")
    print("=" * 65)

    fetcher = OddsFetcher()

    # 1. Try to fetch latest odds
    print("\n📡 Fetching latest odds...")
    new_odds = fetcher.fetch_sporttery()
    if not new_odds:
        new_odds = fetcher.fetch_500com()
    if not new_odds:
        print("   No automatic source available.")
        print("   Use: python src/datapipeline.py --manual")
        return

    # 2. Update matches
    fetcher.update_matches(new_odds)

    # 3. Show movement analysis
    print()
    print(fetcher.get_movement_summary())


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    import argparse

    parser = argparse.ArgumentParser(description='Live Data Pipeline')
    parser.add_argument('--update-odds', action='store_true', help='Fetch and update odds')
    parser.add_argument('--update-results', action='store_true',
                       help='Fetch match results from 竞彩 API and update ELOs')
    parser.add_argument('--manual', action='store_true', help='Manual odds entry')
    parser.add_argument('--track', action='store_true', help='Show odds movement analysis')
    parser.add_argument('--settle', type=str, help='Settle match: "home,away,gh,ga"')
    parser.add_argument('--auto', action='store_true', help='Full auto-update cycle')
    args = parser.parse_args()

    fetcher = OddsFetcher()
    tracker = ResultTracker()

    if args.manual:
        entries = fetcher.manual_entry()
        if entries:
            fetcher.update_matches(entries)

    elif args.settle:
        parts = args.settle.split(',')
        if len(parts) == 4:
            home, away, gh, ga = parts
            tracker.record_result(home.strip(), away.strip(),
                                int(gh.strip()), int(ga.strip()))
        else:
            print("Format: home,away,score_home,score_away")

    elif args.track:
        print(fetcher.get_movement_summary())

    elif args.update_results:
        tracker.batch_settle_from_api()

    elif args.update_odds:
        new_odds = fetcher.fetch_sporttery() or fetcher.fetch_500com()
        if new_odds:
            fetcher.update_matches(new_odds)
        else:
            print("No automatic source. Use --manual to enter odds.")

    elif args.auto:
        auto_update_cycle()

    else:
        parser.print_help()


if __name__ == '__main__':
    main()
