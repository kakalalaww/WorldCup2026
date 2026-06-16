"""
Team Context & Match Enrichment Module
========================================
Enriches match predictions with contextual factors beyond raw ELO.

Features:
  - Recent form factor (last N matches) — ELO modifier
  - Injury/suspension impact quantification
  - Venue database (altitude, climate, capacity, travel)
  - Group scenario analyzer (must-win, dead rubber, etc.)
  - Match importance weighting
  - Head-to-head history
  - Rest days between matches

Usage:
  python src/context.py --form          # Show team form data
  python src/context.py --injuries      # Injury report
  python src/context.py --venue "Mexico City"  # Venue info
  python src/context.py --scenario "A"  # Group A scenario analysis
"""

import json
import os
import sys
import io
import math
from typing import Dict, List, Optional
from dataclasses import dataclass, field
from collections import defaultdict

if not isinstance(sys.stdout, io.TextIOWrapper):
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))
from predictor import PoissonPredictor


# ===========================================================================
# VENUE DATABASE — 2026 World Cup Stadiums
# ===========================================================================

@dataclass
class Venue:
    name: str
    city: str
    country: str
    altitude_m: float        # meters above sea level
    capacity: int
    climate: str             # 'temperate', 'hot', 'humid', 'high_altitude', 'indoor'
    avg_temp_june: float     # Celsius
    avg_temp_july: float
    timezone: str
    surface: str = 'natural'


VENUES_2026 = {
    # Mexico
    'Estadio Azteca': Venue('Estadio Azteca', 'Mexico City', 'Mexico',
                            2240, 87523, 'high_altitude', 22, 20, 'CST', 'natural'),
    'Estadio BBVA': Venue('Estadio BBVA', 'Monterrey', 'Mexico',
                          537, 53500, 'hot', 30, 32, 'CST', 'natural'),
    'Estadio Akron': Venue('Estadio Akron', 'Guadalajara', 'Mexico',
                           1566, 48100, 'high_altitude', 27, 25, 'CST', 'natural'),

    # USA
    'MetLife Stadium': Venue('MetLife Stadium', 'New York/New Jersey', 'USA',
                             3, 82500, 'temperate', 25, 28, 'EST', 'artificial'),
    'AT&T Stadium': Venue('AT&T Stadium', 'Dallas', 'USA',
                          150, 80000, 'hot', 32, 35, 'CST', 'artificial'),
    'Arrowhead Stadium': Venue('Arrowhead Stadium', 'Kansas City', 'USA',
                               270, 76416, 'hot', 28, 31, 'CST', 'natural'),
    'Mercedes-Benz Stadium': Venue('Mercedes-Benz Stadium', 'Atlanta', 'USA',
                                   300, 71000, 'indoor', 24, 24, 'EST', 'artificial'),
    'SoFi Stadium': Venue('SoFi Stadium', 'Los Angeles', 'USA',
                          32, 70240, 'temperate', 22, 24, 'PST', 'artificial'),
    'Levis Stadium': Venue('Levis Stadium', 'San Francisco', 'USA',
                           0, 68500, 'temperate', 20, 21, 'PST', 'natural'),
    'NRG Stadium': Venue('NRG Stadium', 'Houston', 'USA',
                         15, 72220, 'indoor', 24, 24, 'CST', 'artificial'),
    'Lincoln Financial Field': Venue('Lincoln Financial Field', 'Philadelphia', 'USA',
                                     12, 67594, 'temperate', 24, 27, 'EST', 'natural'),
    'Gillette Stadium': Venue('Gillette Stadium', 'Boston', 'USA',
                              70, 65878, 'temperate', 22, 25, 'EST', 'artificial'),
    'Hard Rock Stadium': Venue('Hard Rock Stadium', 'Miami', 'USA',
                               2, 65326, 'hot_humid', 30, 32, 'EST', 'natural'),
    'Lumen Field': Venue('Lumen Field', 'Seattle', 'USA',
                         10, 68740, 'temperate', 19, 22, 'PST', 'artificial'),

    # Canada
    'BMO Field': Venue('BMO Field', 'Toronto', 'Canada',
                        80, 45000, 'temperate', 22, 25, 'EST', 'natural'),
    'BC Place': Venue('BC Place', 'Vancouver', 'Canada',
                      5, 54320, 'temperate', 18, 21, 'PST', 'artificial'),
}

# Team base camps (approximate — will be updated when announced)
TEAM_BASES = {
    'USA': 'Los Angeles', 'Mexico': 'Mexico City', 'Canada': 'Toronto',
    'Brazil': 'Miami', 'Argentina': 'Dallas', 'France': 'New York/New Jersey',
    'England': 'Atlanta', 'Spain': 'San Francisco', 'Germany': 'Boston',
    'Portugal': 'Houston', 'Netherlands': 'Philadelphia',
    # Default: assigned to nearest host city
}


# ===========================================================================
# TEAM FORM TRACKER
# ===========================================================================

@dataclass
class RecentMatch:
    date: str
    opponent: str
    score_home: int
    score_away: int
    home_game: bool
    competition: str          # 'Friendly', 'WCQ', 'Nations League', etc.


@dataclass
class TeamForm:
    team: str
    recent_matches: List[RecentMatch] = field(default_factory=list)
    form_rating: float = 0.0        # -1.0 to +1.0 (momentum factor)
    goals_scored_avg: float = 0.0
    goals_conceded_avg: float = 0.0
    form_trend: str = 'neutral'      # 'rising', 'falling', 'neutral'


class FormTracker:
    """
    Track and quantify recent team form.

    Form rating modifies ELO by ±50 points based on recent results.
    """

    FORM_WINDOW = 10          # Number of recent matches to consider
    ELO_FORM_MODIFIER = 50    # Max ELO adjustment from form

    def __init__(self, data_path: str = 'data/context/team_form.json'):
        self.data_path = data_path
        self.teams_form: Dict[str, TeamForm] = {}
        self._load()

    def _load(self):
        os.makedirs(os.path.dirname(self.data_path), exist_ok=True)
        if os.path.exists(self.data_path):
            with open(self.data_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            for team, info in data.items():
                if not isinstance(info, dict):
                    continue  # Skip metadata fields like _description, _updated
                matches = [RecentMatch(**m) for m in info.get('recent_matches', [])]
                self.teams_form[team] = TeamForm(
                    team=team,
                    recent_matches=matches,
                    form_rating=info.get('form_rating', 0),
                    goals_scored_avg=info.get('goals_scored_avg', 0),
                    goals_conceded_avg=info.get('goals_conceded_avg', 0),
                    form_trend=info.get('form_trend', 'neutral'),
                )

    def save(self):
        os.makedirs(os.path.dirname(self.data_path), exist_ok=True)
        data = {}
        for team, form in self.teams_form.items():
            data[team] = {
                'team': team,
                'recent_matches': [m.__dict__ for m in form.recent_matches],
                'form_rating': form.form_rating,
                'goals_scored_avg': form.goals_scored_avg,
                'goals_conceded_avg': form.goals_conceded_avg,
                'form_trend': form.form_trend,
            }
        with open(self.data_path, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2, ensure_ascii=False)

    def add_match(self, team: str, match: RecentMatch):
        """Add a recent match result for a team."""
        if team not in self.teams_form:
            self.teams_form[team] = TeamForm(team=team)

        form = self.teams_form[team]
        form.recent_matches.append(match)

        # Keep only last FORM_WINDOW matches
        form.recent_matches = sorted(
            form.recent_matches, key=lambda m: m.date, reverse=True
        )[:self.FORM_WINDOW]

        # Recalculate form rating
        self._calculate_form(form)

    def _calculate_form(self, form: TeamForm):
        """Calculate form rating from recent matches."""
        if not form.recent_matches:
            form.form_rating = 0.0
            return

        n = len(form.recent_matches)
        scores = []

        for i, match in enumerate(form.recent_matches):
            # Weight: more recent = higher weight
            weight = 1.0 / (i + 1) ** 0.5  # Decaying weights

            if match.home_game:
                gf = match.score_home
                ga = match.score_away
            else:
                gf = match.score_away
                ga = match.score_home

            if gf > ga:
                result_score = 1.0
            elif gf == ga:
                result_score = 0.33
            else:
                result_score = 0.0

            # Goal difference bonus
            gd_bonus = (gf - ga) * 0.1

            # Competition weight
            comp_weight = {
                'WCQ': 1.0, 'Nations League': 0.8,
                'Continental': 0.9, 'Friendly': 0.4,
            }.get(match.competition, 0.6)

            scores.append(weight * (result_score + gd_bonus) * comp_weight)

        total_weight = sum(1.0 / (i + 1) ** 0.5 for i in range(n))
        raw_rating = sum(scores) / total_weight if total_weight > 0 else 0

        # Normalize to [-1, 1]
        form.form_rating = max(-1.0, min(1.0, (raw_rating - 0.33) * 2.0))

        # Goals averages
        all_gf = []
        all_ga = []
        for m in form.recent_matches:
            if m.home_game:
                all_gf.append(m.score_home)
                all_ga.append(m.score_away)
            else:
                all_gf.append(m.score_away)
                all_ga.append(m.score_home)

        form.goals_scored_avg = np.mean(all_gf) if all_gf else 0
        form.goals_conceded_avg = np.mean(all_ga) if all_ga else 0

        # Trend
        if n >= 3:
            recent_avg = sum(scores[:min(3, n)]) / min(3, n)
            older_avg = sum(scores[min(3, n):min(6, n)]) / max(1, min(3, n - 3))
            if recent_avg > older_avg + 0.1:
                form.form_trend = 'rising'
            elif recent_avg < older_avg - 0.1:
                form.form_trend = 'falling'
            else:
                form.form_trend = 'neutral'

    def get_form_modifier(self, team: str) -> float:
        """Get ELO modification from recent form (±50 ELO max)."""
        if team not in self.teams_form:
            return 0.0
        return self.teams_form[team].form_rating * self.ELO_FORM_MODIFIER

    def report(self) -> str:
        """Generate form report for all teams."""
        lines = ["=" * 70, "  TEAM FORM REPORT", "=" * 70]

        sorted_teams = sorted(
            self.teams_form.items(),
            key=lambda x: x[1].form_rating, reverse=True
        )

        for team, form in sorted_teams:
            if not form.recent_matches:
                continue
            trend_emoji = {'rising': '📈', 'falling': '📉', 'neutral': '➡️'}[form.form_trend]
            modifier = self.get_form_modifier(team)
            lines.append(
                f"  {trend_emoji} {team:<20} Form: {form.form_rating:+.2f} "
                f"(ELO ±{modifier:+.0f}) | "
                f"GF: {form.goals_scored_avg:.1f}/gm | "
                f"GA: {form.goals_conceded_avg:.1f}/gm | "
                f"Last {len(form.recent_matches)} matches"
            )

        return '\n'.join(lines)


# ===========================================================================
# INJURY TRACKER
# ===========================================================================

@dataclass
class InjuryInfo:
    player: str
    team: str
    position: str              # 'GK', 'DEF', 'MID', 'FWD'
    status: str                # 'out', 'doubtful', 'probable', 'fit'
    importance: float          # 0-1 — how critical this player is to the team
    description: str = ''


class InjuryTracker:
    """
    Track player injuries and quantify team strength impact.
    """

    def __init__(self, data_path: str = 'data/context/injuries.json'):
        self.data_path = data_path
        self.injuries: Dict[str, List[InjuryInfo]] = defaultdict(list)
        self._load()

    def _load(self):
        os.makedirs(os.path.dirname(self.data_path), exist_ok=True)
        if os.path.exists(self.data_path):
            with open(self.data_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            for team, players in data.items():
                self.injuries[team] = [InjuryInfo(**p) for p in players]

    def save(self):
        os.makedirs(os.path.dirname(self.data_path), exist_ok=True)
        data = {}
        for team, players in self.injuries.items():
            data[team] = [p.__dict__ for p in players]
        with open(self.data_path, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2, ensure_ascii=False)

    def add_injury(self, team: str, player: str, position: str,
                   status: str, importance: float, description: str = ''):
        """Add or update an injury."""
        info = InjuryInfo(player, team, position, status, importance, description)

        # Remove existing entry for this player
        self.injuries[team] = [p for p in self.injuries[team] if p.player != player]
        self.injuries[team].append(info)
        self.save()

    def team_strength_impact(self, team: str) -> float:
        """
        Calculate team strength reduction from injuries.
        Returns a multiplier: 1.0 = full strength, 0.85 = 15% reduced.
        """
        if team not in self.injuries:
            return 1.0

        impact = 0.0
        for injury in self.injuries[team]:
            status_weight = {
                'out': 1.0, 'doubtful': 0.6, 'probable': 0.2, 'fit': 0.0,
            }.get(injury.status, 0.5)
            impact += injury.importance * status_weight

        # Cap at 25% reduction (even with many injuries, team still functions)
        return max(0.75, 1.0 - impact * 0.25)

    def report(self) -> str:
        """Generate injury report."""
        lines = ["=" * 70, "  INJURY & AVAILABILITY REPORT", "=" * 70]

        for team, injuries in sorted(self.injuries.items()):
            active = [i for i in injuries if i.status in ('out', 'doubtful')]
            if not active:
                continue

            impact = self.team_strength_impact(team)
            lines.append(f"\n  {team} (Strength: {impact:.0%}):")

            for i in sorted(active, key=lambda x: x.importance, reverse=True):
                status_emoji = {'out': '🔴', 'doubtful': '🟡', 'probable': '🟢'}[i.status]
                lines.append(
                    f"    {status_emoji} {i.player} ({i.position}) — "
                    f"Importance: {i.importance:.0%}"
                )
                if i.description:
                    lines.append(f"       {i.description}")

        if len(lines) == 2:
            lines.append("\n  ✅ No significant injuries reported.")

        return '\n'.join(lines)


# ===========================================================================
# GROUP SCENARIO ANALYZER
# ===========================================================================

class ScenarioAnalyzer:
    """
    Analyze group stage scenarios — who needs what result.

    This is critical for match importance weighting:
    - Dead rubber (both qualified/eliminated) → possibly lower intensity
    - Must-win for one team → motivation boost
    - Draw is enough → defensive approach
    """

    def __init__(self):
        pass

    def analyze_group(self, group: str, standings: List[Dict]) -> Dict:
        """
        Analyze scenarios for a group given current standings.

        standings: [{team, played, points, gd, gf}, ...]
        """
        # Sort by points, GD, GF
        sorted_teams = sorted(standings,
                             key=lambda s: (s['points'], s['gd'], s['gf']),
                             reverse=True)

        scenarios = {}

        for i, team in enumerate(sorted_teams):
            position = i + 1
            team_name = team['team']

            # Determine scenario
            if position <= 2:
                # In qualification position
                gap_to_3rd = team['points'] - sorted_teams[2]['points'] if len(sorted_teams) > 2 else 99
                if gap_to_3rd >= 4 and team['played'] >= 2:
                    scenario = 'qualified'
                    motivation = 0.7  # Might rest players
                elif gap_to_3rd >= 1:
                    scenario = 'advantage'
                    motivation = 1.0
                else:
                    scenario = 'tight'
                    motivation = 1.2  # Must fight
            elif position == 3:
                gap_to_2nd = sorted_teams[1]['points'] - team['points'] if len(sorted_teams) > 1 else 0
                if gap_to_2nd >= 4 and team['played'] >= 2:
                    scenario = 'near_eliminated'
                    motivation = 0.8
                elif gap_to_2nd <= 3:
                    scenario = 'contending'
                    motivation = 1.3  # Fighting for qualification
                else:
                    scenario = 'long_shot'
                    motivation = 0.9
            else:
                scenario = 'eliminated'
                motivation = 0.5  # Playing for pride

            scenarios[team_name] = {
                'position': position,
                'scenario': scenario,
                'motivation_factor': motivation,
                'points': team['points'],
                'played': team['played'],
            }

        return scenarios

    def match_importance(self, home: str, away: str,
                         home_scenario: Dict, away_scenario: Dict) -> float:
        """
        Calculate match importance (0-1) for ELO modification.

        High importance → both teams highly motivated → closer to true ELO
        Low importance → dead rubber → ELO advantage may not fully manifest
        """
        h_motivation = home_scenario.get('motivation_factor', 1.0)
        a_motivation = away_scenario.get('motivation_factor', 1.0)

        # Motivation differential affects effective ELO gap
        return 0.5 + 0.5 * (h_motivation + a_motivation) / 2.0


# ===========================================================================
# MATCH CONTEXT ENRICHER
# ===========================================================================

class MatchContextEnricher:
    """
    Combines all context sources to enrich match predictions.

    Usage:
        enricher = MatchContextEnricher(predictor)
        adjusted_elo_diff = enricher.enrich(home, away, venue_name)
    """

    def __init__(self, predictor: PoissonPredictor = None):
        self.predictor = predictor or PoissonPredictor()
        self.form_tracker = FormTracker()
        self.injury_tracker = InjuryTracker()
        self.scenario_analyzer = ScenarioAnalyzer()

    def get_venue(self, venue_name: str) -> Optional[Venue]:
        """Look up venue by name or city."""
        if venue_name in VENUES_2026:
            return VENUES_2026[venue_name]
        for name, venue in VENUES_2026.items():
            if venue_name.lower() in name.lower() or venue_name.lower() in venue.city.lower():
                return venue
        return None

    def altitude_impact(self, venue: Venue, home: str, away: str) -> float:
        """
        Calculate altitude advantage in ELO points.

        Teams accustomed to altitude (Mexico, Bolivia, etc.) have less
        disadvantage at high altitude. Teams from sea level struggle most.
        """
        if venue.altitude_m < 500:
            return 0.0

        # Altitude impact roughly doubles per 1000m
        alt_factor = (venue.altitude_m / 1000) ** 1.5

        # Base altitude effect: ~50 ELO per 1000m for unacclimatized teams
        base_effect = alt_factor * 50

        # Check if home team is altitude-accustomed
        home_base = TEAM_BASES.get(home, '')
        away_base = TEAM_BASES.get(away, '')

        home_venue = self.get_venue(home_base) if home_base else None
        away_venue = self.get_venue(away_base) if away_base else None

        # Teams from high altitude locations get a discount
        home_alt = home_venue.altitude_m if home_venue else 0
        away_alt = away_venue.altitude_m if away_venue else 0

        # Effective advantage for home team
        home_acclimation = min(1.0, home_alt / 1000)
        away_acclimation = min(1.0, away_alt / 1000)

        net_advantage = base_effect * (home_acclimation - away_acclimation)

        return net_advantage

    # City coordinates (lat, lon) for haversine distance
    CITY_COORDS = {
        # Mexico
        'Mexico City': (19.43, -99.13), 'Monterrey': (25.67, -100.31),
        'Guadalajara': (20.66, -103.35),
        # USA
        'New York/New Jersey': (40.82, -74.07), 'Dallas': (32.78, -96.80),
        'Kansas City': (39.10, -94.58), 'Atlanta': (33.75, -84.39),
        'Los Angeles': (33.94, -118.41), 'San Francisco': (37.71, -122.15),
        'Houston': (29.75, -95.34), 'Philadelphia': (39.90, -75.17),
        'Boston': (42.09, -71.26), 'Miami': (25.96, -80.14),
        'Seattle': (47.60, -122.33),
        # Canada
        'Toronto': (43.68, -79.63), 'Vancouver': (49.28, -123.12),
    }

    @staticmethod
    def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
        """Great-circle distance between two (lat, lon) points in km."""
        r = 6371.0
        dlat = math.radians(lat2 - lat1)
        dlon = math.radians(lon2 - lon1)
        a = (math.sin(dlat / 2) ** 2 +
             math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) *
             math.sin(dlon / 2) ** 2)
        return r * 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))

    def travel_to_venue(self, team: str, venue_name: str) -> float:
        """
        Estimate one team's travel burden to the venue in ELO points.

        Returns a negative value because travel is a fatigue cost.
        """
        if not venue_name:
            return 0.0

        base_city = TEAM_BASES.get(team, '')
        venue = self.get_venue(venue_name)
        if not base_city or not venue:
            return 0.0

        coords_base = self.CITY_COORDS.get(base_city)
        coords_venue = self.CITY_COORDS.get(venue.city)
        if not coords_base or not coords_venue:
            return 0.0

        dist_km = self._haversine_km(
            coords_base[0], coords_base[1],
            coords_venue[0], coords_venue[1],
        )
        return -dist_km / 3000.0 * 10.0

    def travel_diff(self, home: str, away: str, venue_name: str) -> float:
        """
        Relative travel effect in home-minus-away ELO space.

        If away travels more, the modifier is positive for the home team.
        """
        if not venue_name:
            return 0.0
        home_cost = self.travel_to_venue(home, venue_name)
        away_cost = self.travel_to_venue(away, venue_name)
        return home_cost - away_cost

    def enrich_elo_diff(self, home: str, away: str,
                        venue_name: str = '',
                        group: str = '', matchday: int = 1,
                        standings: List[Dict] = None,
                        neutral_venue: bool = True) -> float:
        """
        Calculate enriched ELO differential including all context factors.

        Returns: effective ELO difference (home - away).
        """
        base_diff = self.predictor.get_elo(home) - self.predictor.get_elo(away)

        modifiers = []
        explanations = []

        # 1. Recent form — only if data exists for at least one team
        home_has_form = home in self.form_tracker.teams_form
        away_has_form = away in self.form_tracker.teams_form
        if home_has_form or away_has_form:
            form_mod = (self.form_tracker.get_form_modifier(home) -
                        self.form_tracker.get_form_modifier(away))
            if abs(form_mod) > 5:
                modifiers.append(('Form', form_mod))

        # 2. Injuries — only if data exists
        home_has_inj = home in self.injury_tracker.injuries
        away_has_inj = away in self.injury_tracker.injuries
        if home_has_inj or away_has_inj:
            home_strength = self.injury_tracker.team_strength_impact(home)
            away_strength = self.injury_tracker.team_strength_impact(away)
            injury_mod = (home_strength - away_strength) * 100
            if abs(injury_mod) > 5:
                modifiers.append(('Injuries', injury_mod))

        # 3. Altitude — always computed if venue provided
        if venue_name:
            venue = self.get_venue(venue_name)
            if venue and venue.altitude_m > 500:
                alt_mod = self.altitude_impact(venue, home, away)
                if abs(alt_mod) > 5:
                    modifiers.append((f'Altitude ({venue.altitude_m}m)', alt_mod))

        # 4. Travel fatigue — only meaningful when the venue is known
        travel_mod = self.travel_diff(home, away, venue_name)
        if abs(travel_mod) > 5:
            modifiers.append(('Travel', travel_mod))

        # 5. Group scenario — only if standings provided
        if standings and group:
            scenarios = self.scenario_analyzer.analyze_group(group, standings)
            h_scenario = scenarios.get(home, {})
            a_scenario = scenarios.get(away, {})
            h_mot = h_scenario.get('motivation_factor', 1.0)
            a_mot = a_scenario.get('motivation_factor', 1.0)
            mot_mod = (h_mot - a_mot) * 30
            if abs(mot_mod) > 5:
                modifiers.append(('Motivation', mot_mod))

        # Sum all modifiers
        effective_diff = base_diff
        for name, mod in modifiers:
            effective_diff += mod
            explanations.append(f"    {name}: {mod:+.0f} ELO")

        return effective_diff


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    import argparse

    parser = argparse.ArgumentParser(description='Team Context & Match Enrichment')
    parser.add_argument('--form', action='store_true', help='Show team form report')
    parser.add_argument('--injuries', action='store_true', help='Show injury report')
    parser.add_argument('--venue', type=str, help='Show venue info')
    parser.add_argument('--venues', action='store_true', help='List all 2026 venues')
    parser.add_argument('--enrich', type=str, help='Enrich a match: "home,away,venue"')
    args = parser.parse_args()

    form_tracker = FormTracker()
    injury_tracker = InjuryTracker()

    if args.venues:
        print("\n🏟️  2026 WORLD CUP VENUES\n")
        for name, v in sorted(VENUES_2026.items(), key=lambda x: x[1].city):
            print(f"  {v.city}, {v.country} — {name}")
            print(f"    Altitude: {v.altitude_m}m | Capacity: {v.capacity:,} | "
                  f"Climate: {v.climate}")
            print(f"    June: {v.avg_temp_june}°C | July: {v.avg_temp_july}°C")

    elif args.venue:
        venue = VENUES_2026.get(args.venue)
        if not venue:
            # Search by city
            for name, v in VENUES_2026.items():
                if args.venue.lower() in name.lower() or args.venue.lower() in v.city.lower():
                    venue = v
                    break
        if venue:
            print(f"\n🏟️  {venue.name} — {venue.city}, {venue.country}")
            print(f"   Altitude: {venue.altitude_m}m")
            print(f"   Capacity: {venue.capacity:,}")
            print(f"   Climate: {venue.climate}")
            print(f"   Avg Temp: {venue.avg_temp_june}°C (Jun) / {venue.avg_temp_july}°C (Jul)")
            print(f"   Surface: {venue.surface}")
        else:
            print(f"Venue '{args.venue}' not found.")

    elif args.form:
        print(form_tracker.report())

    elif args.injuries:
        print(injury_tracker.report())

    elif args.enrich:
        parts = args.enrich.split(',')
        if len(parts) >= 2:
            home, away = parts[0].strip(), parts[1].strip()
            venue = parts[2].strip() if len(parts) > 2 else ''
            enricher = MatchContextEnricher()
            eff_diff = enricher.enrich_elo_diff(home, away, venue)
            base_diff = enricher.predictor.get_elo(home) - enricher.predictor.get_elo(away)
            print(f"\n🔍 {home} vs {away}")
            print(f"   Base ELO diff: {base_diff:+.0f}")
            print(f"   Enriched diff: {eff_diff:+.0f}")
            print(f"   Context impact: {eff_diff - base_diff:+.0f} ELO")

    else:
        parser.print_help()


if __name__ == '__main__':
    main()
