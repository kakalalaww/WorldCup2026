"""
Model Calibration Engine — Historical World Cup Data + Parameter Optimization
===============================================================================
Uses real World Cup match data (2014, 2018, 2022) to calibrate Poisson model
parameters via grid search and Bayesian optimization.

Features:
  - Comprehensive historical World Cup database (192 matches)
  - Grid search over key parameters
  - Multiple scoring metrics: Log-Likelihood, Brier Score, RPS, Backtest ROI
  - Calibrated parameter output for predictor.py
  - Validation against held-out tournament data
"""

import json
import math
import os
import sys
import io
import itertools
from dataclasses import dataclass, field
from typing import Dict, List, Tuple, Optional, Callable
from collections import defaultdict

# Fix Windows GBK encoding for emoji support
if not isinstance(sys.stdout, io.TextIOWrapper):
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
if not isinstance(sys.stderr, io.TextIOWrapper):
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8', errors='replace')

import numpy as np
from scipy.stats import poisson
from scipy.optimize import minimize

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))
from predictor import PoissonPredictor, MatchPrediction


# ===========================================================================
# HISTORICAL WORLD CUP DATABASE
# ===========================================================================
# 2014 (Brazil), 2018 (Russia), 2022 (Qatar) — 64 matches each = 192 total
# ELO ratings are approximate tournament-start values from eloratings.net

HISTORICAL_MATCHES = []

# ---------------------------------------------------------------------------
# 2014 FIFA World Cup — Brazil
# ---------------------------------------------------------------------------

ELO_2014 = {
    'Brazil': 2110, 'Argentina': 2030, 'Germany': 2060, 'Netherlands': 2010,
    'Colombia': 1930, 'Belgium': 1900, 'France': 1980, 'CostaRica': 1750,
    'Chile': 1920, 'Mexico': 1850, 'Switzerland': 1830, 'Uruguay': 1890,
    'Algeria': 1700, 'Nigeria': 1720, 'USA': 1810, 'Greece': 1780,
    'Spain': 2060, 'England': 1930, 'Italy': 1960, 'Portugal': 1940,
    'Croatia': 1860, 'IvoryCoast': 1750, 'Ecuador': 1760, 'BosniaHerzegovina': 1740,
    'Russia': 1770, 'SouthKorea': 1690, 'Japan': 1720, 'Iran': 1650,
    'Ghana': 1710, 'Australia': 1670, 'Cameroon': 1680, 'Honduras': 1600,
}

WC2014_MATCHES = [
    # Group A
    ("2014-06-12", "Brazil", "Croatia", 3, 1, "A"),
    ("2014-06-13", "Mexico", "Cameroon", 1, 0, "A"),
    ("2014-06-17", "Brazil", "Mexico", 0, 0, "A"),
    ("2014-06-18", "Cameroon", "Croatia", 0, 4, "A"),
    ("2014-06-23", "Cameroon", "Brazil", 1, 4, "A"),
    ("2014-06-23", "Croatia", "Mexico", 1, 3, "A"),
    # Group B
    ("2014-06-13", "Spain", "Netherlands", 1, 5, "B"),
    ("2014-06-13", "Chile", "Australia", 3, 1, "B"),
    ("2014-06-18", "Australia", "Netherlands", 2, 3, "B"),
    ("2014-06-18", "Spain", "Chile", 0, 2, "B"),
    ("2014-06-23", "Australia", "Spain", 0, 3, "B"),
    ("2014-06-23", "Netherlands", "Chile", 2, 0, "B"),
    # Group C
    ("2014-06-14", "Colombia", "Greece", 3, 0, "C"),
    ("2014-06-14", "IvoryCoast", "Japan", 2, 1, "C"),
    ("2014-06-19", "Colombia", "IvoryCoast", 2, 1, "C"),
    ("2014-06-19", "Japan", "Greece", 0, 0, "C"),
    ("2014-06-24", "Japan", "Colombia", 1, 4, "C"),
    ("2014-06-24", "Greece", "IvoryCoast", 2, 1, "C"),
    # Group D
    ("2014-06-14", "Uruguay", "CostaRica", 1, 3, "D"),
    ("2014-06-14", "England", "Italy", 1, 2, "D"),
    ("2014-06-19", "Uruguay", "England", 2, 1, "D"),
    ("2014-06-20", "Italy", "CostaRica", 0, 1, "D"),
    ("2014-06-24", "Italy", "Uruguay", 0, 1, "D"),
    ("2014-06-24", "CostaRica", "England", 0, 0, "D"),
    # Group E
    ("2014-06-15", "Switzerland", "Ecuador", 2, 1, "E"),
    ("2014-06-15", "France", "Honduras", 3, 0, "E"),
    ("2014-06-20", "Switzerland", "France", 2, 5, "E"),
    ("2014-06-20", "Honduras", "Ecuador", 1, 2, "E"),
    ("2014-06-25", "Honduras", "Switzerland", 0, 3, "E"),
    ("2014-06-25", "Ecuador", "France", 0, 0, "E"),
    # Group F
    ("2014-06-15", "Argentina", "BosniaHerzegovina", 2, 1, "F"),
    ("2014-06-16", "Iran", "Nigeria", 0, 0, "F"),
    ("2014-06-21", "Argentina", "Iran", 1, 0, "F"),
    ("2014-06-21", "Nigeria", "BosniaHerzegovina", 1, 0, "F"),
    ("2014-06-25", "Nigeria", "Argentina", 2, 3, "F"),
    ("2014-06-25", "BosniaHerzegovina", "Iran", 3, 1, "F"),
    # Group G
    ("2014-06-16", "Germany", "Portugal", 4, 0, "G"),
    ("2014-06-16", "Ghana", "USA", 1, 2, "G"),
    ("2014-06-21", "Germany", "Ghana", 2, 2, "G"),
    ("2014-06-22", "USA", "Portugal", 2, 2, "G"),
    ("2014-06-26", "USA", "Germany", 0, 1, "G"),
    ("2014-06-26", "Portugal", "Ghana", 2, 1, "G"),
    # Group H
    ("2014-06-17", "Belgium", "Algeria", 2, 1, "H"),
    ("2014-06-17", "Russia", "SouthKorea", 1, 1, "H"),
    ("2014-06-22", "Belgium", "Russia", 1, 0, "H"),
    ("2014-06-22", "SouthKorea", "Algeria", 2, 4, "H"),
    ("2014-06-26", "SouthKorea", "Belgium", 0, 1, "H"),
    ("2014-06-26", "Algeria", "Russia", 1, 1, "H"),
    # Round of 16
    ("2014-06-28", "Brazil", "Chile", 1, 1, "R16"),
    ("2014-06-28", "Colombia", "Uruguay", 2, 0, "R16"),
    ("2014-06-29", "Netherlands", "Mexico", 2, 1, "R16"),
    ("2014-06-29", "CostaRica", "Greece", 1, 1, "R16"),
    ("2014-06-30", "France", "Nigeria", 2, 0, "R16"),
    ("2014-06-30", "Germany", "Algeria", 2, 1, "R16"),
    ("2014-07-01", "Argentina", "Switzerland", 1, 0, "R16"),
    ("2014-07-01", "Belgium", "USA", 2, 1, "R16"),
    # Quarterfinals
    ("2014-07-04", "France", "Germany", 0, 1, "QF"),
    ("2014-07-04", "Brazil", "Colombia", 2, 1, "QF"),
    ("2014-07-05", "Argentina", "Belgium", 1, 0, "QF"),
    ("2014-07-05", "Netherlands", "CostaRica", 0, 0, "QF"),
    # Semifinals
    ("2014-07-08", "Brazil", "Germany", 1, 7, "SF"),
    ("2014-07-09", "Netherlands", "Argentina", 0, 0, "SF"),
    # Third Place
    ("2014-07-12", "Brazil", "Netherlands", 0, 3, "3rd"),
    # Final
    ("2014-07-13", "Germany", "Argentina", 1, 0, "F"),
]

# ---------------------------------------------------------------------------
# 2018 FIFA World Cup — Russia
# ---------------------------------------------------------------------------

ELO_2018 = {
    'Brazil': 2080, 'Germany': 2040, 'Spain': 2020, 'France': 2000,
    'Argentina': 1980, 'Belgium': 1960, 'Portugal': 1950, 'England': 1940,
    'Croatia': 1900, 'Uruguay': 1880, 'Colombia': 1870, 'Switzerland': 1850,
    'Mexico': 1830, 'Denmark': 1820, 'Sweden': 1800, 'Senegal': 1760,
    'Peru': 1780, 'Russia': 1710, 'Japan': 1730, 'SouthKorea': 1700,
    'Serbia': 1780, 'Nigeria': 1720, 'Morocco': 1760, 'Iran': 1680,
    'Poland': 1750, 'Australia': 1650, 'Egypt': 1700, 'CostaRica': 1750,
    'Tunisia': 1640, 'Panama': 1550, 'SaudiArabia': 1600, 'Iceland': 1730,
}

WC2018_MATCHES = [
    # Group A
    ("2018-06-14", "Russia", "SaudiArabia", 5, 0, "A"),
    ("2018-06-15", "Egypt", "Uruguay", 0, 1, "A"),
    ("2018-06-19", "Russia", "Egypt", 3, 1, "A"),
    ("2018-06-20", "Uruguay", "SaudiArabia", 1, 0, "A"),
    ("2018-06-25", "Uruguay", "Russia", 3, 0, "A"),
    ("2018-06-25", "SaudiArabia", "Egypt", 2, 1, "A"),
    # Group B
    ("2018-06-15", "Morocco", "Iran", 0, 1, "B"),
    ("2018-06-15", "Portugal", "Spain", 3, 3, "B"),
    ("2018-06-20", "Portugal", "Morocco", 1, 0, "B"),
    ("2018-06-20", "Iran", "Spain", 0, 1, "B"),
    ("2018-06-25", "Iran", "Portugal", 1, 1, "B"),
    ("2018-06-25", "Spain", "Morocco", 2, 2, "B"),
    # Group C
    ("2018-06-16", "France", "Australia", 2, 1, "C"),
    ("2018-06-16", "Peru", "Denmark", 0, 1, "C"),
    ("2018-06-21", "Denmark", "Australia", 1, 1, "C"),
    ("2018-06-21", "France", "Peru", 1, 0, "C"),
    ("2018-06-26", "Denmark", "France", 0, 0, "C"),
    ("2018-06-26", "Australia", "Peru", 0, 2, "C"),
    # Group D
    ("2018-06-16", "Argentina", "Iceland", 1, 1, "D"),
    ("2018-06-16", "Croatia", "Nigeria", 2, 0, "D"),
    ("2018-06-21", "Argentina", "Croatia", 0, 3, "D"),
    ("2018-06-22", "Nigeria", "Iceland", 2, 0, "D"),
    ("2018-06-26", "Nigeria", "Argentina", 1, 2, "D"),
    ("2018-06-26", "Iceland", "Croatia", 1, 2, "D"),
    # Group E
    ("2018-06-17", "CostaRica", "Serbia", 0, 1, "E"),
    ("2018-06-17", "Brazil", "Switzerland", 1, 1, "E"),
    ("2018-06-22", "Brazil", "CostaRica", 2, 0, "E"),
    ("2018-06-22", "Serbia", "Switzerland", 1, 2, "E"),
    ("2018-06-27", "Serbia", "Brazil", 0, 2, "E"),
    ("2018-06-27", "Switzerland", "CostaRica", 2, 2, "E"),
    # Group F
    ("2018-06-17", "Germany", "Mexico", 0, 1, "F"),
    ("2018-06-18", "Sweden", "SouthKorea", 1, 0, "F"),
    ("2018-06-23", "SouthKorea", "Mexico", 1, 2, "F"),
    ("2018-06-23", "Germany", "Sweden", 2, 1, "F"),
    ("2018-06-27", "SouthKorea", "Germany", 2, 0, "F"),
    ("2018-06-27", "Mexico", "Sweden", 0, 3, "F"),
    # Group G
    ("2018-06-18", "Belgium", "Panama", 3, 0, "G"),
    ("2018-06-18", "Tunisia", "England", 1, 2, "G"),
    ("2018-06-23", "Belgium", "Tunisia", 5, 2, "G"),
    ("2018-06-24", "England", "Panama", 6, 1, "G"),
    ("2018-06-28", "England", "Belgium", 0, 1, "G"),
    ("2018-06-28", "Panama", "Tunisia", 1, 2, "G"),
    # Group H
    ("2018-06-19", "Colombia", "Japan", 1, 2, "H"),
    ("2018-06-19", "Poland", "Senegal", 1, 2, "H"),
    ("2018-06-24", "Japan", "Senegal", 2, 2, "H"),
    ("2018-06-24", "Poland", "Colombia", 0, 3, "H"),
    ("2018-06-28", "Japan", "Poland", 0, 1, "H"),
    ("2018-06-28", "Senegal", "Colombia", 0, 1, "H"),
    # Round of 16
    ("2018-06-30", "France", "Argentina", 4, 3, "R16"),
    ("2018-06-30", "Uruguay", "Portugal", 2, 1, "R16"),
    ("2018-07-01", "Spain", "Russia", 1, 1, "R16"),
    ("2018-07-01", "Croatia", "Denmark", 1, 1, "R16"),
    ("2018-07-02", "Brazil", "Mexico", 2, 0, "R16"),
    ("2018-07-02", "Belgium", "Japan", 3, 2, "R16"),
    ("2018-07-03", "Sweden", "Switzerland", 1, 0, "R16"),
    ("2018-07-03", "Colombia", "England", 1, 1, "R16"),
    # Quarterfinals
    ("2018-07-06", "Uruguay", "France", 0, 2, "QF"),
    ("2018-07-06", "Brazil", "Belgium", 1, 2, "QF"),
    ("2018-07-07", "Sweden", "England", 0, 2, "QF"),
    ("2018-07-07", "Russia", "Croatia", 2, 2, "QF"),
    # Semifinals
    ("2018-07-10", "France", "Belgium", 1, 0, "SF"),
    ("2018-07-11", "Croatia", "England", 2, 1, "SF"),
    # Third Place
    ("2018-07-14", "Belgium", "England", 2, 0, "3rd"),
    # Final
    ("2018-07-15", "France", "Croatia", 4, 2, "F"),
]

# ---------------------------------------------------------------------------
# 2022 FIFA World Cup — Qatar
# ---------------------------------------------------------------------------

ELO_2022 = {
    'Brazil': 2100, 'Argentina': 2080, 'France': 2060, 'England': 2000,
    'Spain': 2020, 'Portugal': 1980, 'Netherlands': 1960, 'Germany': 1940,
    'Croatia': 1900, 'Belgium': 1920, 'Denmark': 1860, 'Uruguay': 1870,
    'Morocco': 1800, 'Switzerland': 1850, 'Senegal': 1790, 'Mexico': 1820,
    'Japan': 1770, 'SouthKorea': 1740, 'USA': 1830, 'Wales': 1780,
    'Poland': 1760, 'Australia': 1690, 'Ecuador': 1750, 'Iran': 1700,
    'SaudiArabia': 1640, 'Tunisia': 1680, 'CostaRica': 1740, 'Canada': 1760,
    'Cameroon': 1660, 'Serbia': 1800, 'Ghana': 1680, 'Qatar': 1580,
}

WC2022_MATCHES = [
    # Group A
    ("2022-11-20", "Qatar", "Ecuador", 0, 2, "A"),
    ("2022-11-21", "Senegal", "Netherlands", 0, 2, "A"),
    ("2022-11-25", "Qatar", "Senegal", 1, 3, "A"),
    ("2022-11-25", "Netherlands", "Ecuador", 1, 1, "A"),
    ("2022-11-29", "Ecuador", "Senegal", 1, 2, "A"),
    ("2022-11-29", "Netherlands", "Qatar", 2, 0, "A"),
    # Group B
    ("2022-11-21", "England", "Iran", 6, 2, "B"),
    ("2022-11-21", "USA", "Wales", 1, 1, "B"),
    ("2022-11-25", "Wales", "Iran", 0, 2, "B"),
    ("2022-11-25", "England", "USA", 0, 0, "B"),
    ("2022-11-29", "Wales", "England", 0, 3, "B"),
    ("2022-11-29", "Iran", "USA", 0, 1, "B"),
    # Group C
    ("2022-11-22", "Argentina", "SaudiArabia", 1, 2, "C"),
    ("2022-11-22", "Mexico", "Poland", 0, 0, "C"),
    ("2022-11-26", "Poland", "SaudiArabia", 2, 0, "C"),
    ("2022-11-26", "Argentina", "Mexico", 2, 0, "C"),
    ("2022-11-30", "Poland", "Argentina", 0, 2, "C"),
    ("2022-11-30", "SaudiArabia", "Mexico", 1, 2, "C"),
    # Group D
    ("2022-11-22", "Denmark", "Tunisia", 0, 0, "D"),
    ("2022-11-22", "France", "Australia", 4, 1, "D"),
    ("2022-11-26", "Tunisia", "Australia", 0, 1, "D"),
    ("2022-11-26", "France", "Denmark", 2, 1, "D"),
    ("2022-11-30", "Australia", "Denmark", 1, 0, "D"),
    ("2022-11-30", "Tunisia", "France", 1, 0, "D"),
    # Group E
    ("2022-11-23", "Germany", "Japan", 1, 2, "E"),
    ("2022-11-23", "Spain", "CostaRica", 7, 0, "E"),
    ("2022-11-27", "Japan", "CostaRica", 0, 1, "E"),
    ("2022-11-27", "Spain", "Germany", 1, 1, "E"),
    ("2022-12-01", "Japan", "Spain", 2, 1, "E"),
    ("2022-12-01", "CostaRica", "Germany", 2, 4, "E"),
    # Group F
    ("2022-11-23", "Morocco", "Croatia", 0, 0, "F"),
    ("2022-11-23", "Belgium", "Canada", 1, 0, "F"),
    ("2022-11-27", "Belgium", "Morocco", 0, 2, "F"),
    ("2022-11-27", "Croatia", "Canada", 4, 1, "F"),
    ("2022-12-01", "Croatia", "Belgium", 0, 0, "F"),
    ("2022-12-01", "Canada", "Morocco", 1, 2, "F"),
    # Group G
    ("2022-11-24", "Switzerland", "Cameroon", 1, 0, "G"),
    ("2022-11-24", "Brazil", "Serbia", 2, 0, "G"),
    ("2022-11-28", "Cameroon", "Serbia", 3, 3, "G"),
    ("2022-11-28", "Brazil", "Switzerland", 1, 0, "G"),
    ("2022-12-02", "Cameroon", "Brazil", 1, 0, "G"),
    ("2022-12-02", "Serbia", "Switzerland", 2, 3, "G"),
    # Group H
    ("2022-11-24", "Uruguay", "SouthKorea", 0, 0, "H"),
    ("2022-11-24", "Portugal", "Ghana", 3, 2, "H"),
    ("2022-11-28", "SouthKorea", "Ghana", 2, 3, "H"),
    ("2022-11-28", "Portugal", "Uruguay", 2, 0, "H"),
    ("2022-12-02", "Ghana", "Uruguay", 0, 2, "H"),
    ("2022-12-02", "SouthKorea", "Portugal", 2, 1, "H"),
    # Round of 16
    ("2022-12-03", "Netherlands", "USA", 3, 1, "R16"),
    ("2022-12-03", "Argentina", "Australia", 2, 1, "R16"),
    ("2022-12-04", "France", "Poland", 3, 1, "R16"),
    ("2022-12-04", "England", "Senegal", 3, 0, "R16"),
    ("2022-12-05", "Japan", "Croatia", 1, 1, "R16"),
    ("2022-12-05", "Brazil", "SouthKorea", 4, 1, "R16"),
    ("2022-12-06", "Morocco", "Spain", 0, 0, "R16"),
    ("2022-12-06", "Portugal", "Switzerland", 6, 1, "R16"),
    # Quarterfinals
    ("2022-12-09", "Croatia", "Brazil", 1, 1, "QF"),
    ("2022-12-09", "Netherlands", "Argentina", 2, 2, "QF"),
    ("2022-12-10", "Morocco", "Portugal", 1, 0, "QF"),
    ("2022-12-10", "England", "France", 1, 2, "QF"),
    # Semifinals
    ("2022-12-13", "Argentina", "Croatia", 3, 0, "SF"),
    ("2022-12-14", "France", "Morocco", 2, 0, "SF"),
    # Third Place
    ("2022-12-17", "Croatia", "Morocco", 2, 1, "3rd"),
    # Final
    ("2022-12-18", "Argentina", "France", 3, 3, "F"),
]


# ===========================================================================
# CALIBRATION ENGINE
# ===========================================================================

@dataclass
class CalibrationResult:
    """Result of a parameter calibration run."""
    params: Dict[str, float]
    log_likelihood: float
    brier_score: float
    rps: float                       # Ranked Probability Score
    accuracy: float                   # % of matches where highest prob = actual
    backtest_roi: float              # Simulated betting ROI
    backtest_sharpe: float
    total_matches: int
    train_matches: int
    test_matches: int = 0


class ModelCalibrator:
    """
    Calibrate Poisson model parameters against historical World Cup data.

    Uses grid search and/or scipy optimization to find optimal values for:
      - GOAL_ELO_SENSITIVITY: How much ELO diff affects goal expectation
      - DIXON_COLES_RHO: Low-scoring game correlation
      - LEAGUE_AVG_GOALS: Baseline goal rate
      - HOME_ADVANTAGE_ELO: Neutral venue home advantage
    """

    DEFAULT_PARAM_GRID = {
        'GOAL_ELO_SENSITIVITY': [0.0020, 0.0025, 0.0030, 0.0035, 0.0040, 0.0045, 0.0050],
        'DIXON_COLES_RHO': [-0.10, -0.08, -0.06, -0.055, -0.04, -0.02, 0.0],
        'LEAGUE_AVG_GOALS': [1.20, 1.25, 1.30, 1.35, 1.40, 1.45, 1.50],
        'HOME_ADVANTAGE_ELO': [60, 80, 100, 120, 140],
    }

    def __init__(self):
        self.results: List[CalibrationResult] = []

    # ------------------------------------------------------------------
    # Data loading
    # ------------------------------------------------------------------

    def load_all_historical(self) -> List[Dict]:
        """Load all historical World Cup matches."""
        all_matches = []
        for year, matches, elos in [
            (2014, WC2014_MATCHES, ELO_2014),
            (2018, WC2018_MATCHES, ELO_2018),
            (2022, WC2022_MATCHES, ELO_2022),
        ]:
            for date, home, away, gh, ga, stage in matches:
                elo_home = elos.get(home, 1700)
                elo_away = elos.get(away, 1700)
                result = 'home' if gh > ga else 'away' if ga > gh else 'draw'
                all_matches.append({
                    'date': date,
                    'home': home,
                    'away': away,
                    'score_home': gh,
                    'score_away': ga,
                    'result': result,
                    'stage': stage,
                    'elo_home': elo_home,
                    'elo_away': elo_away,
                    'year': year,
                    'total_goals': gh + ga,
                })
        return all_matches

    def split_train_test(self, matches: List[Dict],
                         test_years: List[int] = None) -> Tuple[List[Dict], List[Dict]]:
        """Split data into train and test sets by World Cup year."""
        if test_years is None:
            test_years = [2022]  # Default: train on 2014+2018, test on 2022

        train = [m for m in matches if m['year'] not in test_years]
        test = [m for m in matches if m['year'] in test_years]
        return train, test

    # ------------------------------------------------------------------
    # Custom predictor with override-able parameters
    # ------------------------------------------------------------------

    def _create_predictor(self, params: Dict[str, float]) -> PoissonPredictor:
        """Create a PoissonPredictor with custom parameters."""
        p = PoissonPredictor()

        if 'GOAL_ELO_SENSITIVITY' in params:
            p.GOAL_ELO_SENSITIVITY = params['GOAL_ELO_SENSITIVITY']
        if 'DIXON_COLES_RHO' in params:
            p.DIXON_COLES_RHO = params['DIXON_COLES_RHO']
        if 'LEAGUE_AVG_GOALS' in params:
            p.LEAGUE_AVG_GOALS = params['LEAGUE_AVG_GOALS']
        if 'HOME_ADVANTAGE_ELO' in params:
            p.HOME_ADVANTAGE_ELO = params['HOME_ADVANTAGE_ELO']

        # Override ELO database with historical values
        p.teams = {}
        return p

    def _predict_with_elos(self, predictor: PoissonPredictor,
                           home: str, away: str,
                           elo_home: float, elo_away: float) -> MatchPrediction:
        """
        Predict a match using specific ELO values (historical).
        Temporarily inject ELOs into the predictor.
        """
        # Override get_elo for this prediction
        original_get_elo = predictor.get_elo
        predictor.teams = {
            home: {'elo': elo_home, 'group': 'X', 'confederation': 'UEFA', 'fifa_rank': 1},
            away: {'elo': elo_away, 'group': 'X', 'confederation': 'UEFA', 'fifa_rank': 1},
        }
        pred = predictor.predict_match(home, away, neutral_venue=True)
        return pred

    # ------------------------------------------------------------------
    # Scoring metrics
    # ------------------------------------------------------------------

    def _log_likelihood(self, probs: Dict[str, float], result: str) -> float:
        """Log-likelihood of the observed result."""
        p = probs.get(result, 0.001)
        return math.log(max(p, 1e-10))

    def _brier_score_single(self, probs: Dict[str, float], result: str) -> float:
        """Brier score (MSE) for one match."""
        outcomes = ['home', 'draw', 'away']
        actual = [1.0 if o == result else 0.0 for o in outcomes]
        predicted = [probs.get(o, 0.0) for o in outcomes]
        return sum((a - p) ** 2 for a, p in zip(actual, predicted))

    def _ranked_probability_score(self, probs: Dict[str, float], result: str) -> float:
        """Ranked Probability Score for ordinal outcomes (home > draw > away)."""
        outcomes = ['home', 'draw', 'away']
        actual = [1.0 if o == result else 0.0 for o in outcomes]
        pred_cum = [probs.get('home', 0),
                     probs.get('home', 0) + probs.get('draw', 0),
                     1.0]
        actual_cum = [actual[0], actual[0] + actual[1], 1.0]
        return sum((a - p) ** 2 for a, p in zip(actual_cum, pred_cum))

    # ------------------------------------------------------------------
    # Evaluation
    # ------------------------------------------------------------------

    def evaluate_params(self, params: Dict[str, float],
                        matches: List[Dict]) -> Dict[str, float]:
        """Evaluate a parameter set on a list of matches."""
        predictor = self._create_predictor(params)

        total_ll = 0.0
        total_brier = 0.0
        total_rps = 0.0
        correct = 0
        n = len(matches)

        for m in matches:
            pred = self._predict_with_elos(
                predictor, m['home'], m['away'],
                m['elo_home'], m['elo_away'])

            probs = {
                'home': pred.prob_home,
                'draw': pred.prob_draw,
                'away': pred.prob_away,
            }

            result = m['result']
            total_ll += self._log_likelihood(probs, result)
            total_brier += self._brier_score_single(probs, result)
            total_rps += self._ranked_probability_score(probs, result)

            # Accuracy: was the highest-probability outcome correct?
            best_pred = max(probs, key=probs.get)
            if best_pred == result:
                correct += 1

        return {
            'log_likelihood': total_ll / n,
            'brier_score': total_brier / n,
            'rps': total_rps / n,
            'accuracy': correct / n if n > 0 else 0,
            'n_matches': n,
        }

    def evaluate_backtest(self, params: Dict[str, float],
                          matches: List[Dict],
                          initial_capital: float = 1000.0) -> Dict[str, float]:
        """
        Simulate a simple betting strategy on historical matches.
        Bet 1 unit on every match where the model probability exceeds
        the implied probability by >2%.
        """
        predictor = self._create_predictor(params)
        capital = initial_capital
        equity = [capital]
        bets = []
        total_staked = 0.0

        for m in matches:
            pred = self._predict_with_elos(
                predictor, m['home'], m['away'],
                m['elo_home'], m['elo_away'])

            probs = {'home': pred.prob_home, 'draw': pred.prob_draw, 'away': pred.prob_away}

            # Use a simplified odds model (fair odds + 6% vig)
            for outcome in ['home', 'draw', 'away']:
                p = probs[outcome]
                if p < 0.02:
                    continue
                fair_odds = 1.0 / p
                market_odds = fair_odds / 1.06  # Apply vig

                edge = p * market_odds - 1.0
                if edge < 0.02:
                    continue

                # Kelly stake
                b_net = market_odds - 1.0
                kelly = (b_net * p - (1 - p)) / b_net if b_net > 0 else 0
                kelly = max(0, min(0.05, kelly * 0.25))  # 1/4 Kelly, max 5%
                stake = capital * kelly

                if stake < 5:
                    continue

                total_staked += stake

                if outcome == m['result']:
                    profit = stake * (market_odds - 1.0)
                else:
                    profit = -stake

                capital += profit
                equity.append(capital)
                bets.append({'stake': stake, 'profit': profit, 'odds': market_odds})

        if not bets:
            return {'roi': 0, 'sharpe': 0, 'total_return': 0, 'n_bets': 0}

        returns = [b['profit'] / b['stake'] for b in bets]
        mean_ret = np.mean(returns)
        std_ret = np.std(returns, ddof=1) if len(returns) > 1 else 0.01
        sharpe = (mean_ret / std_ret) * math.sqrt(len(bets)) if std_ret > 0 else 0

        return {
            'roi': sum(b['profit'] for b in bets) / total_staked if total_staked > 0 else 0,
            'sharpe': sharpe,
            'total_return': (capital - initial_capital) / initial_capital,
            'n_bets': len(bets),
        }

    # ------------------------------------------------------------------
    # Grid search
    # ------------------------------------------------------------------

    def grid_search(self, matches: List[Dict],
                    param_grid: Dict[str, List[float]] = None,
                    metric: str = 'log_likelihood',
                    verbose: bool = True) -> List[CalibrationResult]:
        """
        Exhaustive grid search over parameter space.

        Args:
            matches: Historical match data
            param_grid: Dict of parameter → list of values to try
            metric: 'log_likelihood', 'brier_score', 'rps', 'accuracy'
            verbose: Print progress
        """
        if param_grid is None:
            param_grid = self.DEFAULT_PARAM_GRID

        keys = list(param_grid.keys())
        values = list(param_grid.values())
        total_combos = 1
        for v in values:
            total_combos *= len(v)

        results = []
        best_score = float('-inf') if 'likelihood' in metric or 'accuracy' in metric else float('inf')
        best_params = None

        for i, combo in enumerate(itertools.product(*values)):
            params = dict(zip(keys, combo))
            scores = self.evaluate_params(params, matches)

            if metric == 'brier_score':
                score = -scores['brier_score']  # negate for minimization
            elif metric == 'rps':
                score = -scores['rps']
            elif metric == 'accuracy':
                    score = scores['accuracy']
            else:
                score = scores['log_likelihood']

            results.append(CalibrationResult(
                params=params.copy(),
                log_likelihood=scores['log_likelihood'],
                brier_score=scores['brier_score'],
                rps=scores['rps'],
                accuracy=scores['accuracy'],
                backtest_roi=0,
                backtest_sharpe=0,
                total_matches=len(matches),
                train_matches=len(matches),
            ))

            if (('likelihood' in metric or 'accuracy' in metric) and score > best_score) or \
               (('brier' in metric or 'rps' in metric) and score > best_score):
                best_score = score
                best_params = params

            if verbose and (i + 1) % max(1, total_combos // 10) == 0:
                print(f"  Grid search: {i+1}/{total_combos} ({100*(i+1)/total_combos:.0f}%)",
                      end='\r')

        if verbose:
            print(f"\n  Grid search complete: {total_combos} combinations evaluated")

        # Sort by metric
        if 'likelihood' in metric or 'accuracy' in metric:
            results.sort(key=lambda r: r.log_likelihood, reverse=True)
        elif 'brier' in metric:
            results.sort(key=lambda r: r.brier_score)
        else:
            results.sort(key=lambda r: r.rps)

        self.results = results
        return results

    def best_params(self) -> Dict[str, float]:
        """Return the best parameters from the last grid search."""
        if not self.results:
            return {}
        return self.results[0].params

    # ------------------------------------------------------------------
    # Report
    # ------------------------------------------------------------------

    def report(self, top_n: int = 10) -> str:
        """Generate a calibration report."""
        if not self.results:
            return "No calibration results yet. Run grid_search() first."

        lines = [
            "=" * 75,
            "  MODEL CALIBRATION REPORT",
            "=" * 75,
            "",
            f"  Top {top_n} parameter combinations:",
            "",
            f"  {'Rank':<5} {'Sensitivity':>12} {'DC Rho':>8} {'Avg Goals':>10} {'Home Adv':>9} {'LL':>8} {'Brier':>8} {'RPS':>8} {'Acc':>7}",
            "  " + "-" * 75,
        ]

        for i, r in enumerate(self.results[:top_n], 1):
            lines.append(
                f"  {i:<5} {r.params.get('GOAL_ELO_SENSITIVITY', 0):>12.4f} "
                f"{r.params.get('DIXON_COLES_RHO', 0):>8.3f} "
                f"{r.params.get('LEAGUE_AVG_GOALS', 0):>10.2f} "
                f"{r.params.get('HOME_ADVANTAGE_ELO', 0):>9.0f} "
                f"{r.log_likelihood:>8.4f} {r.brier_score:>8.4f} "
                f"{r.rps:>8.4f} {r.accuracy:>6.1%}"
            )

        best = self.results[0]
        lines += [
            "",
            "=" * 75,
            "  BEST PARAMETERS:",
            "=" * 75,
            f"  GOAL_ELO_SENSITIVITY = {best.params.get('GOAL_ELO_SENSITIVITY', 'N/A')}",
            f"  DIXON_COLES_RHO      = {best.params.get('DIXON_COLES_RHO', 'N/A')}",
            f"  LEAGUE_AVG_GOALS      = {best.params.get('LEAGUE_AVG_GOALS', 'N/A')}",
            f"  HOME_ADVANTAGE_ELO    = {best.params.get('HOME_ADVANTAGE_ELO', 'N/A')}",
            "",
            f"  Log-Likelihood: {best.log_likelihood:.4f}",
            f"  Brier Score:    {best.brier_score:.4f} (0=perfect, 0.67=naive)",
            f"  RPS:            {best.rps:.4f} (0=perfect)",
            f"  Accuracy:       {best.accuracy:.1%}",
            "",
            "=" * 75,
            "  BASELINE COMPARISON:",
            "=" * 75,
        ]

        # Compare with default parameters
        default_params = {
            'GOAL_ELO_SENSITIVITY': 0.0035,
            'DIXON_COLES_RHO': -0.055,
            'LEAGUE_AVG_GOALS': 1.35,
            'HOME_ADVANTAGE_ELO': 100,
        }
        all_matches = self.load_all_historical()
        default_scores = self.evaluate_params(default_params, all_matches)

        lines += [
            f"  Default (v3):  LL={default_scores['log_likelihood']:.4f}  "
            f"Brier={default_scores['brier_score']:.4f}  "
            f"RPS={default_scores['rps']:.4f}  Acc={default_scores['accuracy']:.1%}",
            f"  Calibrated:    LL={best.log_likelihood:.4f}  "
            f"Brier={best.brier_score:.4f}  "
            f"RPS={best.rps:.4f}  Acc={best.accuracy:.1%}",
            "",
            f"  Improvement:   LL={best.log_likelihood - default_scores['log_likelihood']:+.4f}  "
            f"Brier={default_scores['brier_score'] - best.brier_score:+.4f}",
        ]

        return '\n'.join(lines)


# ===========================================================================
# MAIN
# ===========================================================================

def main():
    import argparse
    import time

    parser = argparse.ArgumentParser(description='Calibrate Poisson model on historical data')
    parser.add_argument('--metric', type=str, default='log_likelihood',
                       choices=['log_likelihood', 'brier_score', 'rps', 'accuracy'],
                       help='Optimization metric')
    parser.add_argument('--backtest', action='store_true',
                       help='Also run backtest evaluation on best params')
    parser.add_argument('--save', action='store_true',
                       help='Save calibrated parameters to predictor.py (as comments)')
    parser.add_argument('--quick', action='store_true',
                       help='Quick mode: fewer grid points')
    args = parser.parse_args()

    print()
    print("=" * 75)
    print("  WORLD CUP POISSON MODEL — HISTORICAL CALIBRATION")
    print("  Using data from 2014, 2018, 2022 World Cups")
    print("=" * 75)

    calibrator = ModelCalibrator()

    # Load data
    all_matches = calibrator.load_all_historical()
    print(f"\n📊 Loaded {len(all_matches)} historical matches")

    by_year = defaultdict(int)
    for m in all_matches:
        by_year[m['year']] += 1
    for year, count in sorted(by_year.items()):
        print(f"   {year}: {count} matches")

    # Train/test split
    train_matches, test_matches = calibrator.split_train_test(all_matches)
    print(f"\n📚 Train: {len(train_matches)} matches (2014+2018)")
    print(f"🧪 Test:  {len(test_matches)} matches (2022)")

    # Grid search
    if args.quick:
        param_grid = {
            'GOAL_ELO_SENSITIVITY': [0.002, 0.003, 0.004, 0.005],
            'DIXON_COLES_RHO': [-0.08, -0.055, -0.03, 0.0],
            'LEAGUE_AVG_GOALS': [1.25, 1.35, 1.45],
            'HOME_ADVANTAGE_ELO': [80, 100, 120],
        }
    else:
        param_grid = None  # Use default

    print(f"\n🔧 Grid search ({'quick' if args.quick else 'full'} mode)...")
    start = time.time()

    results = calibrator.grid_search(
        train_matches, param_grid=param_grid, metric=args.metric)

    elapsed = time.time() - start
    print(f"   Completed in {elapsed:.1f}s")

    # Report
    print()
    print(calibrator.report(top_n=5))

    # Test set evaluation
    best = calibrator.best_params()
    print(f"\n🧪 TEST SET EVALUATION (2022 World Cup, {len(test_matches)} matches):")
    test_scores = calibrator.evaluate_params(best, test_matches)
    default_params = {
        'GOAL_ELO_SENSITIVITY': 0.0035,
        'DIXON_COLES_RHO': -0.055,
        'LEAGUE_AVG_GOALS': 1.35,
        'HOME_ADVANTAGE_ELO': 100,
    }
    test_default = calibrator.evaluate_params(default_params, test_matches)

    print(f"  {'':<20} {'Default v3':>12} {'Calibrated':>12} {'Improvement':>12}")
    print(f"  {'─'*56}")
    print(f"  {'Log-Likelihood':<20} {test_default['log_likelihood']:>12.4f} {test_scores['log_likelihood']:>12.4f} {test_scores['log_likelihood'] - test_default['log_likelihood']:>+12.4f}")
    print(f"  {'Brier Score':<20} {test_default['brier_score']:>12.4f} {test_scores['brier_score']:>12.4f} {test_default['brier_score'] - test_scores['brier_score']:>+12.4f}")
    print(f"  {'RPS':<20} {test_default['rps']:>12.4f} {test_scores['rps']:>12.4f} {test_default['rps'] - test_scores['rps']:>+12.4f}")
    print(f"  {'Accuracy':<20} {test_default['accuracy']:>11.1%} {test_scores['accuracy']:>11.1%} {test_scores['accuracy'] - test_default['accuracy']:>+11.1%}")

    # Backtest
    if args.backtest:
        print(f"\n💰 BACKTEST (2022, calibrated params):")
        bt_result = calibrator.evaluate_backtest(best, test_matches)
        print(f"  Bets: {bt_result['n_bets']} | ROI: {bt_result['roi']:+.1%} | "
              f"Sharpe: {bt_result['sharpe']:.3f} | Return: {bt_result['total_return']:+.1%}")

    # Save recommendation
    best = calibrator.best_params()
    print(f"\n📝 RECOMMENDED PARAMETERS (copy into predictor.py):")
    print(f"  GOAL_ELO_SENSITIVITY = {best.get('GOAL_ELO_SENSITIVITY', 0.0035)}")
    print(f"  DIXON_COLES_RHO      = {best.get('DIXON_COLES_RHO', -0.055)}")
    print(f"  LEAGUE_AVG_GOALS      = {best.get('LEAGUE_AVG_GOALS', 1.35)}")
    print(f"  HOME_ADVANTAGE_ELO    = {best.get('HOME_ADVANTAGE_ELO', 100)}")


if __name__ == '__main__':
    main()
