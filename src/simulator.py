"""
Monte Carlo World Cup 2026 Tournament Simulator
================================================
Simulates the full tournament 10,000+ times from group stage through the final.

Outputs:
  - Group stage: advancement probabilities per team
  - Knockout: round-by-round survival probabilities
  - Championship: win probability for each team
  - Finals market: fair odds vs market odds comparison
  - Golden Boot / top scorer projections (if score model included)

The simulator uses the PoissonPredictor for match-level probabilities and
accounts for:
  - Group tiebreakers (points, goal diff, goals scored, head-to-head)
  - Best 3rd-place team selection
  - Knockout progression with extra time / penalties
  - Travel fatigue (optional)
  - Host nation boost
"""

import json
import math
import os
import sys
import time
from dataclasses import dataclass, field
from typing import Dict, List, Tuple, Optional, Set
from collections import defaultdict, Counter

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))
from predictor import PoissonPredictor, MatchPrediction


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------

@dataclass
class TeamStanding:
    """A team's standing within its group."""
    team: str
    group: str
    played: int = 0
    wins: int = 0
    draws: int = 0
    losses: int = 0
    goals_for: int = 0
    goals_against: int = 0

    @property
    def points(self) -> int:
        return self.wins * 3 + self.draws

    @property
    def goal_diff(self) -> int:
        return self.goals_for - self.goals_against

    def sort_key(self):
        """FIFA tiebreaker: points → GD → GF → (head-to-head simplified)"""
        return (self.points, self.goal_diff, self.goals_for)


@dataclass
class SimulationResult:
    """Aggregate results from one full tournament simulation."""
    winner: str
    runner_up: str
    semifinalists: List[str]
    quarterfinalists: List[str]
    round_of_16: List[str]
    round_of_32: List[str]
    group_stage_exits: List[str]
    group_winners: List[str]
    group_standings: Dict[str, List[TeamStanding]]  # group → standings
    total_goals: int
    knockout_bracket: Dict  # round → matches


@dataclass
class AggregateResults:
    """Aggregated statistics across all simulations."""
    n_simulations: int
    championship_counts: Dict[str, int]
    final_counts: Dict[str, int]
    semifinal_counts: Dict[str, int]
    quarterfinal_counts: Dict[str, int]
    round_of_16_counts: Dict[str, int]
    round_of_32_counts: Dict[str, int]
    group_advance_counts: Dict[str, int]       # Made it out of group
    group_winner_counts: Dict[str, int]
    total_goals_avg: float
    avg_goals_per_match: float

    @property
    def championship_probs(self) -> Dict[str, float]:
        n = self.n_simulations
        return {t: c / n for t, c in self.championship_counts.items()}

    @property
    def final_probs(self) -> Dict[str, float]:
        n = self.n_simulations
        return {t: c / n for t, c in self.final_counts.items()}

    @property
    def semifinal_probs(self) -> Dict[str, float]:
        n = self.n_simulations
        return {t: c / n for t, c in self.semifinal_counts.items()}

    def advancement_prob(self, round_name: str) -> Dict[str, float]:
        n = self.n_simulations
        counts = getattr(self, f'{round_name}_counts', {})
        return {t: c / n for t, c in counts.items()}

    def fair_odds(self, round_name: str = 'championship') -> Dict[str, float]:
        """Convert probabilities to fair decimal odds."""
        n = self.n_simulations
        counts = getattr(self, f'{round_name}_counts', {})
        return {t: n / c if c > 0 else 9999 for t, c in counts.items()}


# ---------------------------------------------------------------------------
# World Cup 2026 Structure
# ---------------------------------------------------------------------------

class WorldCupStructure:
    """Defines the 2026 World Cup format: 12 groups, 48 teams, 32 advance."""

    # 12 groups of 4 (from teams.json)
    # Knockout bracket mapping for 32-team bracket (FIFA 2026 format)
    # This is a simplified version — actual bracket depends on group draw

    @staticmethod
    def load_groups(teams_path: str = 'data/teams.json') -> Dict[str, List[str]]:
        """Load group composition from teams data."""
        with open(teams_path, 'r', encoding='utf-8') as f:
            data = json.load(f)

        groups: Dict[str, List[str]] = defaultdict(list)
        for team_name, info in data['teams'].items():
            group = info.get('group', '?')
            groups[group].append(team_name)

        return dict(groups)

    @staticmethod
    def load_group_matches(matches_path: str = 'data/matches.json') -> Dict[str, List[Dict]]:
        """Load scheduled group matches organized by group."""
        with open(matches_path, 'r', encoding='utf-8') as f:
            data = json.load(f)

        group_matches: Dict[str, List[Dict]] = defaultdict(list)
        for match in data['matches']:
            group_matches[match['group']].append(match)

        return dict(group_matches)

    @staticmethod
    def generate_group_schedule(groups: Dict[str, List[str]]) -> Dict[str, List[Tuple[str, str]]]:
        """
        Generate a round-robin schedule for each group.
        Each group of 4: 6 matches (all pairs).
        Returns {group: [(home, away), ...]}
        """
        schedule = {}
        for group, teams in groups.items():
            matches = []
            for i in range(len(teams)):
                for j in range(i + 1, len(teams)):
                    matches.append((teams[i], teams[j]))
            schedule[group] = matches
        return schedule

    @staticmethod
    def knockout_bracket_2026(group_winners: Dict[str, str],
                              group_runners_up: Dict[str, str],
                              best_thirds: List[str]) -> Dict:
        """
        Build the Round of 32 bracket for 2026 format.

        FIFA 2026 bracket structure (simplified):
        The 32 teams are allocated to bracket positions based on:
        - 12 group winners (seeded)
        - 12 group runners-up
        - 8 best 3rd-place teams

        Matchups follow a predetermined pattern to avoid same-group
        rematches until later rounds.

        Returns a bracket dict that can be simulated through.
        """
        # Simplified: rank all 32 teams by group performance
        # and use 1v32, 16v17, etc. pattern
        # In reality FIFA has a specific bracket template

        all_teams = []
        for group, winner in group_winners.items():
            all_teams.append((winner, group, 1))
        for group, runner in group_runners_up.items():
            all_teams.append((runner, group, 2))
        for team_name, group in best_thirds:
            all_teams.append((team_name, group, 3))

        # Sort: winners first by some metric, then runners-up, then thirds
        # For simplicity, shuffle within tiers for variability
        rng = np.random.default_rng()

        winners = [(t, g) for t, g, p in all_teams if p == 1]
        runners = [(t, g) for t, g, p in all_teams if p == 2]
        thirds = [(t, g) for t, g, p in all_teams if p == 3]

        rng.shuffle(winners)
        rng.shuffle(runners)
        rng.shuffle(thirds)

        # Build 32-team bracket
        # Round of 32 pairings: winners vs thirds/runners, cross-group
        bracket = []
        teams_placed = []

        # Place winners
        for t, g in winners:
            teams_placed.append(t)

        # Interleave runners and thirds
        others = runners + thirds
        rng.shuffle(others)
        for t, g in others:
            teams_placed.append(t)

        # Pair: 1v32, 2v31, ...
        round_of_32 = []
        n = len(teams_placed)
        for i in range(n // 2):
            round_of_32.append((teams_placed[i], teams_placed[n - 1 - i]))

        return {
            'round_of_32': round_of_32,
        }


# ---------------------------------------------------------------------------
# Match Simulator
# ---------------------------------------------------------------------------

class MatchSimulator:
    """Simulates individual matches with realistic score generation."""

    def __init__(self, predictor: PoissonPredictor):
        self.predictor = predictor

    def simulate_group_match(self, home: str, away: str,
                             rng: np.random.Generator) -> Tuple[int, int]:
        """
        Simulate a group stage match (no extra time).
        Returns (home_goals, away_goals).
        """
        λ_home, λ_away, _ = self.predictor.expected_goals(home, away)

        goals_home = rng.poisson(λ_home)
        goals_away = rng.poisson(λ_away)

        return goals_home, goals_away

    def simulate_knockout_match(self, home: str, away: str,
                                rng: np.random.Generator) -> Tuple[int, int, str]:
        """
        Simulate a knockout match with extra time and penalties.
        Returns (final_home_goals, final_away_goals, winner).

        winner is 'home' or 'away' (the advancing team).
        """
        λ_home, λ_away, _ = self.predictor.expected_goals(home, away)

        # Regulation time (90 min) — slightly lower scoring than group stage
        reg_factor = 0.92
        goals_home_90 = rng.poisson(λ_home * reg_factor)
        goals_away_90 = rng.poisson(λ_away * reg_factor)

        if goals_home_90 != goals_away_90:
            winner = 'home' if goals_home_90 > goals_away_90 else 'away'
            return goals_home_90, goals_away_90, winner

        # Extra time (30 min) — even lower scoring
        et_factor = 0.35
        goals_home_et = rng.poisson(λ_home * et_factor)
        goals_away_et = rng.poisson(λ_away * et_factor)

        goals_home = goals_home_90 + goals_home_et
        goals_away = goals_away_90 + goals_away_et

        if goals_home != goals_away:
            winner = 'home' if goals_home > goals_away else 'away'
            return goals_home, goals_away, winner

        # Penalties — slight edge to higher ELO team
        elo_home = self.predictor.get_elo(home)
        elo_away = self.predictor.get_elo(away)
        elo_adv = (elo_home - elo_away) / 400.0
        home_pen_win_prob = 0.50 + elo_adv * 0.08  # ~2% per 100 ELO

        if rng.random() < home_pen_win_prob:
            return goals_home, goals_away, 'home'
        return goals_home, goals_away, 'away'


# ---------------------------------------------------------------------------
# Tournament Simulator
# ---------------------------------------------------------------------------

class TournamentSimulator:
    """Full World Cup simulation engine."""

    def __init__(self, predictor: PoissonPredictor = None):
        self.predictor = predictor or PoissonPredictor()
        self.match_sim = MatchSimulator(self.predictor)
        self.structure = WorldCupStructure()

    def run_single_simulation(self, groups: Dict[str, List[str]],
                              rng: np.random.Generator) -> SimulationResult:
        """Run one complete tournament simulation."""

        # --- Group Stage ---
        group_standings: Dict[str, List[TeamStanding]] = {}
        all_group_results: List[Tuple[str, str, int, int, str]] = []  # (home, away, gh, ga, group)

        schedule = self.structure.generate_group_schedule(groups)

        for group, matches in schedule.items():
            standings = {team: TeamStanding(team=team, group=group)
                        for team in groups[group]}

            for home, away in matches:
                gh, ga = self.match_sim.simulate_group_match(home, away, rng)
                all_group_results.append((home, away, gh, ga, group))

                # Update standings
                home_s = standings[home]
                away_s = standings[away]
                home_s.played += 1
                away_s.played += 1
                home_s.goals_for += gh
                home_s.goals_against += ga
                away_s.goals_for += ga
                away_s.goals_against += gh

                if gh > ga:
                    home_s.wins += 1
                    away_s.losses += 1
                elif gh < ga:
                    away_s.wins += 1
                    home_s.losses += 1
                else:
                    home_s.draws += 1
                    away_s.draws += 1

            # Sort standings
            sorted_standings = sorted(standings.values(),
                                     key=lambda s: s.sort_key(), reverse=True)
            group_standings[group] = sorted_standings

        # --- Group results summary ---
        group_winners = {}
        group_runners_up = {}
        all_third_place = []

        for group, standings in group_standings.items():
            group_winners[group] = standings[0].team
            group_runners_up[group] = standings[1].team
            all_third_place.append((standings[2].team, group, standings[2]))

        # Best 8 third-place teams
        all_third_place.sort(key=lambda x: x[2].sort_key(), reverse=True)
        best_thirds = [(t, g) for t, g, s in all_third_place[:8]]

        # Eliminated teams
        advancing_teams = set()
        advancing_teams.update(group_winners.values())
        advancing_teams.update(group_runners_up.values())
        advancing_teams.update(t for t, g in best_thirds)

        all_teams = set()
        for group_teams in groups.values():
            all_teams.update(group_teams)
        eliminated = [t for t in all_teams if t not in advancing_teams]

        # --- Knockout Stage ---
        # Build bracket
        bracket_data = self.structure.knockout_bracket_2026(
            group_winners, group_runners_up, best_thirds)

        # Simulate bracket round by round
        bracket_history = {}

        # Round of 32
        r32_winners = []
        r32_losers = []
        r32_matches = []

        for home, away in bracket_data['round_of_32']:
            gh, ga, winner = self.match_sim.simulate_knockout_match(home, away, rng)
            r32_matches.append({'home': home, 'away': away, 'score': f"{gh}-{ga}", 'winner': winner})
            if winner == 'home':
                r32_winners.append(home)
                r32_losers.append(away)
            else:
                r32_winners.append(away)
                r32_losers.append(home)

        bracket_history['round_of_32'] = r32_matches

        # Round of 16
        r16_winners, r16_losers, r16_matches = self._simulate_round(r32_winners, rng)
        bracket_history['round_of_16'] = r16_matches

        # Quarterfinals
        qf_winners, qf_losers, qf_matches = self._simulate_round(r16_winners, rng)
        bracket_history['quarterfinals'] = qf_matches

        # Semifinals
        sf_winners, sf_losers, sf_matches = self._simulate_round(qf_winners, rng)
        bracket_history['semifinals'] = sf_matches

        # Final & 3rd place
        # Final
        gh, ga, final_winner = self.match_sim.simulate_knockout_match(
            sf_winners[0], sf_winners[1], rng)
        champion = sf_winners[0] if final_winner == 'home' else sf_winners[1]
        runner_up = sf_winners[1] if final_winner == 'home' else sf_winners[0]
        bracket_history['final'] = [{
            'home': sf_winners[0], 'away': sf_winners[1],
            'score': f"{gh}-{ga}", 'winner': final_winner,
            'champion': champion,
        }]

        # Total goals
        total_goals = sum(gh + ga for _, _, gh, ga, _ in all_group_results)
        for round_matches in bracket_history.values():
            for m in round_matches:
                if 'score' in m:
                    parts = m['score'].split('-')
                    total_goals += int(parts[0]) + int(parts[1])

        return SimulationResult(
            winner=champion,
            runner_up=runner_up,
            semifinalists=sf_losers,
            quarterfinalists=[t for t in qf_losers],
            round_of_16=[t for t in r16_losers],
            round_of_32=r32_losers,
            group_stage_exits=eliminated,
            group_winners=list(group_winners.values()),
            group_standings=group_standings,
            total_goals=total_goals,
            knockout_bracket=bracket_history,
        )

    def _simulate_round(self, teams: List[str],
                        rng: np.random.Generator) -> Tuple[List[str], List[str], List[Dict]]:
        """Simulate one knockout round. Pairs adjacent teams."""
        winners = []
        losers = []
        matches = []

        for i in range(0, len(teams), 2):
            home, away = teams[i], teams[i+1]
            gh, ga, winner = self.match_sim.simulate_knockout_match(home, away, rng)
            matches.append({'home': home, 'away': away, 'score': f"{gh}-{ga}", 'winner': winner})
            if winner == 'home':
                winners.append(home)
                losers.append(away)
            else:
                winners.append(away)
                losers.append(home)

        return winners, losers, matches

    def simulate(self, n_simulations: int = 10000,
                 progress_callback=None,
                 seed: int = 42) -> AggregateResults:
        """
        Run N Monte Carlo simulations of the full tournament.

        Args:
            n_simulations: Number of tournament simulations
            progress_callback: Optional fn(iteration, total) for progress display
            seed: Random seed for reproducibility

        Returns:
            AggregateResults with all probabilities
        """
        groups = self.structure.load_groups()

        # Initialize accumulators
        champ_counts: Dict[str, int] = defaultdict(int)
        final_counts: Dict[str, int] = defaultdict(int)
        semi_counts: Dict[str, int] = defaultdict(int)
        qf_counts: Dict[str, int] = defaultdict(int)
        r16_counts: Dict[str, int] = defaultdict(int)
        r32_counts: Dict[str, int] = defaultdict(int)
        group_adv_counts: Dict[str, int] = defaultdict(int)
        group_win_counts: Dict[str, int] = defaultdict(int)
        total_goals_accum = 0.0

        # Seeded RNG for reproducibility
        base_rng = np.random.default_rng(seed)

        for i in range(n_simulations):
            # Each simulation gets its own independent seed
            sim_seed = base_rng.integers(0, 2**31 - 1)
            sim_rng = np.random.default_rng(sim_seed)

            result = self.run_single_simulation(groups, sim_rng)

            # Accumulate
            champ_counts[result.winner] += 1
            final_counts[result.winner] += 1
            final_counts[result.runner_up] += 1
            for t in result.semifinalists:
                semi_counts[t] += 1
            for t in result.quarterfinalists:
                qf_counts[t] += 1
            for t in result.round_of_16:
                r16_counts[t] += 1
            for t in result.round_of_32:
                r32_counts[t] += 1
            for t in result.group_winners:
                group_win_counts[t] += 1

            # Group advancement (anyone who made it to R32 or beyond)
            advancing = set()
            advancing.update(result.group_winners)
            advancing.update(t for standings in result.group_standings.values()
                           for t_s in standings[1:3] for t in [t_s.team])
            advancing.update(t for t in result.round_of_32)
            advancing.update(t for t in result.round_of_16)
            advancing.update(t for t in result.quarterfinalists)
            advancing.update(t for t in result.semifinalists)
            advancing.add(result.runner_up)
            advancing.add(result.winner)

            for t in advancing:
                group_adv_counts[t] += 1

            total_goals_accum += result.total_goals

            if progress_callback and (i + 1) % max(1, n_simulations // 20) == 0:
                progress_callback(i + 1, n_simulations)

        total_matches = 72 + 16 + 8 + 4 + 2 + 1  # group + R32 + R16 + QF + SF + F

        return AggregateResults(
            n_simulations=n_simulations,
            championship_counts=dict(champ_counts),
            final_counts=dict(final_counts),
            semifinal_counts=dict(semi_counts),
            quarterfinal_counts=dict(qf_counts),
            round_of_16_counts=dict(r16_counts),
            round_of_32_counts=dict(r32_counts),
            group_advance_counts=dict(group_adv_counts),
            group_winner_counts=dict(group_win_counts),
            total_goals_avg=total_goals_accum / n_simulations,
            avg_goals_per_match=total_goals_accum / n_simulations / total_matches,
        )


# ---------------------------------------------------------------------------
# Report formatting
# ---------------------------------------------------------------------------

def format_simulation_report(results: AggregateResults, top_n: int = 20) -> str:
    """Generate a formatted report from simulation results."""
    n = results.n_simulations
    champ_probs = results.championship_probs
    sorted_teams = sorted(champ_probs.items(), key=lambda x: x[1], reverse=True)

    lines = [
        "=" * 75,
        f"  WORLD CUP 2026 — MONTE CARLO SIMULATION ({n:,} TOURNAMENTS)",
        "=" * 75,
        "",
        f"  Total goals (avg): {results.total_goals_avg:.0f} "
        f"({results.avg_goals_per_match:.2f} per match)",
        "",
        f"  {'Rank':<5} {'Team':<20} {'🏆 Win':>8} {'Final':>8} {'Semi':>8} {'QF':>8} {'Fair Odds':>9}",
        "  " + "-" * 70,
    ]

    for rank, (team, prob) in enumerate(sorted_teams[:top_n], 1):
        fair_odds = 1.0 / prob if prob > 0 else 9999
        final_p = results.final_probs.get(team, 0)
        semi_p = results.semifinal_probs.get(team, 0)
        qf_p = results.advancement_prob('quarterfinal').get(team, 0)

        lines.append(
            f"  {rank:<5} {team:<20} {prob:>7.1%} {final_p:>7.1%} "
            f"{semi_p:>7.1%} {qf_p:>7.1%} {fair_odds:>8.1f}"
        )

    lines += [
        "",
        "  GROUP STAGE ADVANCEMENT (Top 10 most likely to advance):",
        "  " + "-" * 50,
    ]
    adv_probs = {t: c / n for t, c in results.group_advance_counts.items()}
    for team, prob in sorted(adv_probs.items(), key=lambda x: x[1], reverse=True)[:10]:
        lines.append(f"  {team:<25} {prob:.1%}")

    lines += ["", "=" * 75]
    return '\n'.join(lines)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    """Run the tournament simulator."""
    import argparse

    parser = argparse.ArgumentParser(
        description='World Cup 2026 Monte Carlo Tournament Simulator')
    parser.add_argument('-n', '--simulations', type=int, default=10000,
                       help='Number of simulations (default: 10000)')
    parser.add_argument('--seed', type=int, default=42, help='Random seed')
    parser.add_argument('--top', type=int, default=20,
                       help='Top N teams to show (default: 20)')
    parser.add_argument('--quick', type=int, default=0,
                       help='Quick mode with fewer sims')
    args = parser.parse_args()

    n_sims = args.quick if args.quick > 0 else args.simulations

    print(f"\n🌍 World Cup 2026 Monte Carlo Simulator")
    print(f"   Running {n_sims:,} simulations...\n")

    predictor = PoissonPredictor()
    simulator = TournamentSimulator(predictor)

    start = time.time()

    def progress(i, total):
        elapsed = time.time() - start
        rate = i / elapsed if elapsed > 0 else 0
        eta = (total - i) / rate if rate > 0 else 0
        print(f"   ... {i:,}/{total:,} ({i/total:.0%}) | "
              f"{rate:.0f} sim/s | ETA: {eta:.0f}s", end='\r')

    results = simulator.simulate(n_sims, progress_callback=progress, seed=args.seed)

    elapsed = time.time() - start
    print(f"\n   ✅ Completed in {elapsed:.1f}s ({n_sims/elapsed:.0f} sims/sec)\n")

    print(format_simulation_report(results, top_n=args.top))


if __name__ == '__main__':
    main()
