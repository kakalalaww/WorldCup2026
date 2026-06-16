"""
World Cup 2026 Match Predictor v3 — True Poisson Model
========================================================
ELO → Expected Goals → Poisson distribution → All market probabilities.

Markets supported:
  - 1X2 (Win/Draw/Loss)
  - Correct Score (top-N scorelines with probabilities)
  - Over/Under (0.5, 1.5, 2.5, 3.5, 4.5)
  - Both Teams To Score (BTTS)
  - Asian Handicap (any handicap level)
  - Exact Total Goals

Model features:
  - ELO-to-goals conversion calibrated on international football
  - Dixon-Coles low-scoring adjustment (captures 0-0, 1-0, 0-1, 1-1 correlations)
  - Host nation bonus for 2026 co-hosts (USA, Mexico, Canada)
  - Separate home/neutral venue handling
"""

import math
from dataclasses import dataclass, field
from typing import Dict, Tuple, Optional

from scipy.stats import poisson

from core import (
    STRATEGY_VERSION,
    UnknownTeamError,
    TeamRegistry,
    get_team_registry,
    normalize_team_name,
)
from logger import log


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------

@dataclass
class MatchPrediction:
    """Complete match prediction across all supported markets."""
    home: str
    away: str
    elo_diff: float                        # Effective ELO diff (positive = home favored)

    # Expected goals
    expected_goals_home: float
    expected_goals_away: float

    # 1X2 market
    raw_expected_score: float             # Raw score-matrix implied expected points
    exec_expected_score: float            # Regularized execution-layer expected points
    raw_prob_home: float
    raw_prob_draw: float
    raw_prob_away: float
    exec_prob_home: float
    exec_prob_draw: float
    exec_prob_away: float
    exec_fair_odds_home: float
    exec_fair_odds_draw: float
    exec_fair_odds_away: float

    # Score matrix — top scorelines with probabilities
    score_matrix: Dict[str, float] = field(default_factory=dict)

    # Full normalized score matrix.  This is intentionally separate from
    # score_matrix because score_matrix is display-only top-N output.
    full_score_matrix: Dict[Tuple[int, int], float] = field(default_factory=dict)

    # Over/Under — {threshold: (over_prob, under_prob)}
    over_under: Dict[float, Tuple[float, float]] = field(default_factory=dict)

    # BTTS — (yes_prob, no_prob)
    btts: Tuple[float, float] = (0.0, 0.0)

    # Exact total goals distribution
    total_goals_dist: Dict[int, float] = field(default_factory=dict)

    # Provenance / governance
    model_version: str = STRATEGY_VERSION
    probability_layer: str = "raw+exec"
    context_applied: bool = False
    context_components: Tuple[str, ...] = ()
    identity_resolution_mode: str = "strict"

    @property
    def expected_score(self) -> float:
        """Backward-compatible alias: execution-layer expected points."""
        return self.exec_expected_score

    @property
    def prob_home(self) -> float:
        """Backward-compatible alias: execution-layer home win probability."""
        return self.exec_prob_home

    @property
    def prob_draw(self) -> float:
        """Backward-compatible alias: execution-layer draw probability."""
        return self.exec_prob_draw

    @property
    def prob_away(self) -> float:
        """Backward-compatible alias: execution-layer away win probability."""
        return self.exec_prob_away

    @property
    def fair_odds_home(self) -> float:
        """Backward-compatible alias: execution-layer fair odds."""
        return self.exec_fair_odds_home

    @property
    def fair_odds_draw(self) -> float:
        """Backward-compatible alias: execution-layer fair odds."""
        return self.exec_fair_odds_draw

    @property
    def fair_odds_away(self) -> float:
        """Backward-compatible alias: execution-layer fair odds."""
        return self.exec_fair_odds_away

    def most_likely_score(self) -> Tuple[str, float]:
        """Return (score_str, prob) of the most likely exact score."""
        if not self.score_matrix:
            return ("?", 0)
        best = max(self.score_matrix.items(), key=lambda x: x[1])
        return best

    def handicap_prob(self, handicap: float) -> Tuple[float, float, float]:
        """
        Asian handicap probabilities.
        Returns (home_covers, push, away_covers).
        handicap is from home perspective: -0.5 means home gives 0.5 goals.
        """
        h_cover = 0.0
        push = 0.0

        if self.full_score_matrix:
            items = self.full_score_matrix.items()
        else:
            # Backward-compatible fallback for older serialized predictions.
            # Less accurate because score_matrix only contains the displayed
            # top scorelines, but prevents a hard crash.
            items = []
            for score_str, prob in self.score_matrix.items():
                h, a = map(int, score_str.split('-'))
                items.append(((h, a), prob))

        total = 0.0
        for (h, a), prob in items:
            total += prob
            margin = h - a + handicap
            if margin > 0:
                h_cover += prob
            elif margin == 0:
                push += prob
        if total <= 0:
            return (0.0, 0.0, 1.0)
        h_cover /= total
        push /= total
        a_cover = max(0.0, 1.0 - h_cover - push)
        return (h_cover, push, a_cover)


# ---------------------------------------------------------------------------
# Poisson Predictor
# ---------------------------------------------------------------------------

class PoissonPredictor:  # Keeping class name for backward compatibility
    """
    True Poisson-model match predictor.

    Pipeline:
      ELO ratings → Expected Goals (λ) → Poisson probabilities → All markets.

    Calibration targets (international football, 2010–2022 World Cups):
      - Average goals per team per match: ~1.35
      - Home win: ~42%, Draw: ~26%, Away win: ~32% (neutral: ~38/27/35)
      - 0-0 about 8% of matches
      - Over 2.5: ~48%
      - BTTS Yes: ~50%
    """

    # --- Model parameters ---
    HOME_ADVANTAGE_ELO = 80.0       # Neutral venue home advantage (calibrated, was 100)
    HOST_BONUS = 50.0               # Additional bonus for actual host nations
    ELO_SCALE = 400.0               # Standard ELO scale

    # ELO → goals conversion
    # Calibrated on 2014+2018 World Cups (128 matches), validated on 2022 (64 matches)
    # Grid search over 144 param combinations; metric: log-likelihood
    LEAGUE_AVG_GOALS = 1.42         # World Cup avg goals/team (~2.84 total, close to empirical)
    GOAL_ELO_SENSITIVITY = 0.0050   # ELO→goals sensitivity (increased for sharper fav/dog split)

    # Dixon-Coles low-scoring correlation parameter.
    # ρ < 0 ⇒ fewer draws than independent Poisson (the empirical norm in football).
    # ρ ≈ -0.05 is typical for international tournaments; produces realistic 0-0
    # (~7-8%), 1-0, 0-1, and 1-1 probabilities without a separate ad-hoc fix.
    # v5: restored to a small data-consistent negative value.  The zero-inflation
    # layer now serves only as a safety floor, not the primary 0-0 mechanism.
    DIXON_COLES_RHO = -0.05

    # --- Knockout Stage Adjustment ---
    # Knockout matches average ~2.4 total goals vs ~2.84 for group stage.
    # Applied as a multiplier on λ when matchday >= 4 (Round of 32 onward).
    # Source: FIFA World Cup 2010-2022 knockout-stage goal averages.
    KNOCKOUT_GOAL_REDUCTION = 0.85

    # --- Zero-Inflated Poisson (safety floor only) ---
    # With DC ρ=-0.05, the primary 0-0 mechanism is the Dixon-Coles τ factor.
    # Zero-inflation now acts only as a floor for extremely defensive matchups
    # (λ_total < 1.5) where even DC may understate 0-0 probability.
    ZERO_INFLATION_BASE = 0.04         # v5: reduced — DC handles the heavy lifting
    ZERO_INFLATION_DECAY = 0.025       # Faster taper — zero only for very low λ
    ZERO_INFLATION_MIN = 0.005         # Near-zero floor above λ≈3

    # --- Attack/Defense Decomposition ---
    # attack_elo = elo + (attack_share - 0.5) × SPREAD
    # defense_elo = elo - (attack_share - 0.5) × SPREAD
    # v5: SPREAD=200. At 400 the CONMEBOL/AFC swing was +40 ELO which produced
    # ~0.10 xG shifts — plausible but unvalidated on out-of-sample data.
    # At 200, CONMEBOL(0.55)→+10/-10 vs AFC(0.45)→-10/+10 creates net +20 swing,
    # producing ~0.05 xG shift. Conservative until empirically validated.
    ATTACK_DEFENSE_SPREAD = 200.0

    # Confederation attack shares: > 0.5 = attack-oriented.
    # Derived from 2014-2022 World Cup goals-scored-per-match by confederation.
    CONFEDERATION_ATTACK_SHARE = {
        'CONMEBOL': 0.53,
        'UEFA': 0.50,
        'CAF': 0.48,
        'AFC': 0.47,
        'CONCACAF': 0.50,
        'OFC': 0.42,
    }

    # Computation limits
    MAX_GOALS = 8                   # Truncate Poisson at this many goals
    MAX_LAMBDA = 5.5                # Cap xG for any team (prevent absurd blowouts)
    MIN_LAMBDA = 0.25               # Floor xG (underdogs retain some threat)

    def __init__(self, teams_data_path: str = 'data/teams.json'):
        self.teams_data_path = teams_data_path
        self.team_registry: TeamRegistry = get_team_registry(teams_data_path)
        self.teams: Dict[str, dict] = {
            record.team_id: dict(record.info)
            for record in self.team_registry.records.values()
        }
        self.context_enricher = None  # Set via set_context_enricher()
        self.use_context = False
        self.strict_team_lookup = False
        self.identity_quarantine: list[dict] = []

    def set_context_enricher(self, enricher):
        """Wire up the context enrichment module for form/injuries/venue/etc.

        Without this, context dicts passed to predict_match() are silently ignored.
        Call this once during system initialization to activate the full pipeline.
        """
        self.context_enricher = enricher

    def _resolve_team_key(self, team_name: str, *, strict: Optional[bool] = None) -> Optional[str]:
        strict_lookup = self.strict_team_lookup if strict is None else strict

        if team_name in self.teams:
            return team_name

        try:
            resolved = normalize_team_name(team_name, strict=strict_lookup)
        except UnknownTeamError:
            if strict_lookup:
                raise
            return None

        if resolved in self.teams:
            return resolved

        # Backward-compatible fallback for ad-hoc test fixtures or temporary
        # overridden self.teams dicts keyed by raw names.
        team_lower = team_name.lower()
        resolved_lower = resolved.lower()
        for key in self.teams:
            key_lower = key.lower()
            if key_lower in (team_lower, resolved_lower):
                return key
        return None

    def clear_identity_quarantine(self) -> None:
        self.identity_quarantine.clear()

    def quarantine_identity_issue(
        self,
        *,
        source: str,
        raw_home: str = "",
        raw_away: str = "",
        translated_home: str = "",
        translated_away: str = "",
        reason: str = "",
        raw: Optional[Dict] = None,
    ) -> None:
        self.identity_quarantine.append({
            "source": source,
            "raw_home": raw_home,
            "raw_away": raw_away,
            "translated_home": translated_home,
            "translated_away": translated_away,
            "reason": reason,
            "raw": dict(raw or {}),
        })

    # ------------------------------------------------------------------
    # ELO helpers
    # ------------------------------------------------------------------

    def get_elo(self, team_name: str, *, strict: Optional[bool] = None) -> float:
        """Get ELO rating using canonical team resolution."""
        team_key = self._resolve_team_key(team_name, strict=strict)
        if team_key and team_key in self.teams:
            return self.teams[team_key]['elo']
        if strict or (strict is None and self.strict_team_lookup):
            raise UnknownTeamError(f"Team '{team_name}' not found in database")
        log.warning(f"Team '{team_name}' not found in database, using default ELO 1700")
        return 1700.0

    def get_team_info(self, team_name: str, *, strict: Optional[bool] = None) -> Optional[dict]:
        """Get full team info dict using canonical team resolution."""
        team_key = self._resolve_team_key(team_name, strict=strict)
        if team_key:
            return self.teams.get(team_key)
        return None

    def serialize_teams_payload(self) -> Dict[str, Dict]:
        """Render current ELO state back to the teams.json storage shape."""
        payload: Dict[str, Dict] = {}
        for record in self.team_registry.records.values():
            current = dict(record.info)
            live_info = self.teams.get(record.team_id)
            if live_info and live_info.get('elo') is not None:
                current['elo'] = round(float(live_info['elo']), 1)
            payload[record.storage_key] = current
        return {"teams": payload}

    # ------------------------------------------------------------------
    # Core model: ELO → Expected Goals → Poisson probabilities
    # ------------------------------------------------------------------

    def _get_attack_defense_elo(self, team: str) -> Tuple[float, float]:
        """
        Decompose team ELO into attack and defense components.

        Uses confederation-based heuristics for attack/defense split.
        Teams from attacking confederations (CONMEBOL) have higher attack ELO;
        defensive confederations (AFC, OFC) have higher defense ELO.
        """
        elo = self.get_elo(team)
        info = self.get_team_info(team)

        if info:
            conf = info.get('confederation', 'UEFA')
        else:
            conf = 'UEFA'

        attack_share = self.CONFEDERATION_ATTACK_SHARE.get(conf, 0.50)
        spread = self.ATTACK_DEFENSE_SPREAD

        attack_elo = elo + (attack_share - 0.5) * spread
        defense_elo = elo - (attack_share - 0.5) * spread

        return attack_elo, defense_elo

    def expected_goals(self, home: str, away: str,
                       neutral_venue: bool = True,
                       context: Optional[Dict] = None) -> Tuple[float, float, float]:
        """
        Convert ELO ratings to expected goals (λ).

        Uses attack/defense decomposition for more accurate goal prediction:
          λ_home = baseline × exp(θ × (attack_home - defense_away + home_adv) / 2)
          λ_away = baseline × exp(θ × (attack_away - defense_home) / 2)

        This captures style matchups: strong attack vs weak defense → more goals.

        Returns (λ_home, λ_away, effective_elo_diff).
        """
        strict_lookup = self.strict_team_lookup
        if self._resolve_team_key(home, strict=strict_lookup) is None:
            raise UnknownTeamError(f"Team '{home}' not found in database")
        if self._resolve_team_key(away, strict=strict_lookup) is None:
            raise UnknownTeamError(f"Team '{away}' not found in database")

        attack_h, defense_h = self._get_attack_defense_elo(home)
        attack_a, defense_a = self._get_attack_defense_elo(away)

        elo_diff_total = self.get_elo(home) - self.get_elo(away)

        # Home advantage
        home_adv = 0.0
        if not neutral_venue:
            home_adv += self.HOME_ADVANTAGE_ELO
        if home in ('Mexico', 'USA', 'Canada'):
            home_adv += self.HOST_BONUS

        effective_diff = elo_diff_total + home_adv

        context_delta = 0.0
        enricher = getattr(self, 'context_enricher', None)
        context_components = []
        if context and enricher and getattr(self, 'use_context', False):
            enriched = enricher.enrich_elo_diff(
                home=home,
                away=away,
                venue_name=context.get('venue_name', ''),
                group=context.get('group', ''),
                matchday=context.get('matchday', 1),
                standings=context.get('standings'),
                neutral_venue=neutral_venue,
            )
            base_no_context = self.get_elo(home) - self.get_elo(away)
            context_delta = enriched - base_no_context
            effective_diff += context_delta
            if abs(context_delta) > 1e-9:
                context_components.append("effective_elo_context")

        # Attack vs Defense → expected goals
        # Home attack vs Away defense
        λ_home = self.LEAGUE_AVG_GOALS * math.exp(
            self.GOAL_ELO_SENSITIVITY * (attack_h - defense_a + home_adv + context_delta) / 2.0)
        # Away attack vs Home defense
        λ_away = self.LEAGUE_AVG_GOALS * math.exp(
            self.GOAL_ELO_SENSITIVITY * (attack_a - defense_h - context_delta) / 2.0)

        # Knockout stage: teams play more conservatively, ~15% fewer goals.
        # Matchday >= 4 = Round of 32 onward (12 groups × 3 matchdays each = 36
        # group-stage matchdays, knockout starts matchday 4).
        if context and context.get('matchday', 1) >= 4:
            λ_home *= self.KNOCKOUT_GOAL_REDUCTION
            λ_away *= self.KNOCKOUT_GOAL_REDUCTION

        # Cap extreme λ values to prevent absurd predictions
        # Best teams should not exceed ~4.5 xG even against weakest opponents
        λ_home = min(λ_home, self.MAX_LAMBDA)
        λ_away = min(λ_away, self.MAX_LAMBDA)

        # Safety floor (underdogs retain some threat)
        λ_home = max(self.MIN_LAMBDA, λ_home)
        λ_away = max(self.MIN_LAMBDA, λ_away)

        return λ_home, λ_away, effective_diff

    @staticmethod
    def _regularize_1x2(raw_home: float, raw_draw: float, raw_away: float) -> Tuple[float, float, float]:
        """Regularize raw 1X2 probabilities into an execution layer."""
        α = 0.2
        n = 1.0
        exec_home = (raw_home * n + α * 0.38) / (n + α)
        exec_draw = (raw_draw * n + α * 0.27) / (n + α)
        exec_away = (raw_away * n + α * 0.35) / (n + α)
        total = exec_home + exec_draw + exec_away
        if total <= 0:
            return 1 / 3, 1 / 3, 1 / 3
        return exec_home / total, exec_draw / total, exec_away / total

    def _dixon_coles_adjustment(self, h: int, a: int,
                                 λ_home: float, λ_away: float) -> float:
        """
        Dixon-Coles (1997) adjustment for low-scoring games.

        Standard independent Poisson overestimates draw frequency in football.
        The DC adjustment applies a correlation factor for {0,1}×{0,1} scorelines:

          P(h,a) = τ_{h,a}(λ_h, λ_a) × Poisson(h|λ_h) × Poisson(a|λ_a)

        where:
          τ(0,0) = 1 - λ_h λ_a ρ
          τ(0,1) = 1 + λ_h ρ
          τ(1,0) = 1 + λ_a ρ
          τ(1,1) = 1 - ρ
          τ(h,a) = 1 otherwise

        ρ < 0 ⇒ fewer draws than independent model.
        """
        if h > 1 or a > 1:
            return 1.0

        ρ = self.DIXON_COLES_RHO

        if h == 0 and a == 0:
            return max(0.0, 1.0 - λ_home * λ_away * ρ)
        elif h == 0 and a == 1:
            return max(0.0, 1.0 + λ_home * ρ)
        elif h == 1 and a == 0:
            return max(0.0, 1.0 + λ_away * ρ)
        elif h == 1 and a == 1:
            return max(0.0, 1.0 - ρ)

        return 1.0

    def _zero_inflation_prob(self, λ_home: float, λ_away: float) -> float:
        """
        Zero-inflation probability π for 0-0 scoreline.

        Higher when total expected goals is low (defensive matchup).
        π = max(0.02, ZERO_INFLATION_BASE - ZERO_INFLATION_DECAY × max(0, λ_h + λ_a - 1.0))
        """
        total_λ = λ_home + λ_away
        π = self.ZERO_INFLATION_BASE - self.ZERO_INFLATION_DECAY * max(0, total_λ - 1.0)
        return max(self.ZERO_INFLATION_MIN, min(0.15, π))

    def _score_probability(self, h: int, a: int,
                           λ_home: float, λ_away: float) -> float:
        """
        Probability of exact score (h, a) under Zero-Inflated DC-Poisson model.

        P(0,0) = π + (1-π) × Poisson(0|λ_h) × Poisson(0|λ_a) × τ(0,0)
        P(h,a) = (1-π) × Poisson(h|λ_h) × Poisson(a|λ_a) × τ(h,a)  for (h,a) ≠ (0,0)
        """
        π = self._zero_inflation_prob(λ_home, λ_away)
        p = poisson.pmf(h, λ_home) * poisson.pmf(a, λ_away)
        τ = self._dixon_coles_adjustment(h, a, λ_home, λ_away)

        base_prob = p * τ

        if h == 0 and a == 0:
            return π + (1.0 - π) * base_prob
        else:
            return (1.0 - π) * base_prob

    def _score_distribution(self, λ_home: float, λ_away: float) -> Dict[Tuple[int, int], float]:
        """
        Full normalized score distribution over 0..MAX_GOALS.

        All downstream markets must use this helper rather than the top-N
        display score_matrix.  Using only top scorelines materially overstates
        deep handicap cover probabilities and was the root cause of the
        previous RSPF/AH mispricing.
        """
        raw_scores: Dict[Tuple[int, int], float] = {}
        for h in range(self.MAX_GOALS + 1):
            for a in range(self.MAX_GOALS + 1):
                raw_scores[(h, a)] = self._score_probability(h, a, λ_home, λ_away)

        total = sum(raw_scores.values())
        if total < 1e-12:
            return {(0, 0): 1.0}
        return {k: v / total for k, v in raw_scores.items()}

    # ------------------------------------------------------------------
    # Full match prediction
    # ------------------------------------------------------------------

    def predict_match(self, home: str, away: str,
                      neutral_venue: bool = True,
                      context: Optional[Dict] = None) -> MatchPrediction:
        """
        Full match prediction — all markets from a single Poisson model run.
        """
        λ_home, λ_away, elo_diff = self.expected_goals(home, away, neutral_venue, context=context)

        # --- Compute normalized score probabilities for all (h, a) ---
        score_dict = self._score_distribution(λ_home, λ_away)

        # --- 1X2 ---
        raw_prob_home = sum(p for (h, a), p in score_dict.items() if h > a)
        raw_prob_draw = sum(p for (h, a), p in score_dict.items() if h == a)
        raw_prob_away = sum(p for (h, a), p in score_dict.items() if h < a)
        exec_prob_home, exec_prob_draw, exec_prob_away = self._regularize_1x2(
            raw_prob_home, raw_prob_draw, raw_prob_away
        )

        # Fair odds
        fair_home = 1.0 / exec_prob_home if exec_prob_home > 0.002 else 500.0
        fair_draw = 1.0 / exec_prob_draw if exec_prob_draw > 0.002 else 500.0
        fair_away = 1.0 / exec_prob_away if exec_prob_away > 0.002 else 500.0

        # Expected score
        raw_expected_score = raw_prob_home + 0.5 * raw_prob_draw
        exec_expected_score = exec_prob_home + 0.5 * exec_prob_draw

        # --- Top scorelines ---
        top_scores = dict(sorted(score_dict.items(), key=lambda x: x[1], reverse=True)[:12])
        score_matrix = {f"{h}-{a}": p for (h, a), p in top_scores.items()}

        # --- Over/Under ---
        over_under: Dict[float, Tuple[float, float]] = {}
        for threshold in (0.5, 1.5, 2.5, 3.5, 4.5):
            over_p = sum(p for (h, a), p in score_dict.items() if h + a > threshold)
            over_under[threshold] = (over_p, 1.0 - over_p)

        # --- BTTS ---
        btts_yes = sum(p for (h, a), p in score_dict.items() if h > 0 and a > 0)
        btts = (btts_yes, 1.0 - btts_yes)

        # --- Exact total goals distribution ---
        total_goals: Dict[int, float] = {}
        for total_g in range(0, 2 * self.MAX_GOALS + 1):
            p = sum(prob for (h, a), prob in score_dict.items() if h + a == total_g)
            if p > 0.0001:
                total_goals[total_g] = p

        context_components: Tuple[str, ...] = ()
        context_applied = bool(
            context and getattr(self, 'context_enricher', None) and getattr(self, 'use_context', False)
        )
        if context_applied:
            bits = []
            if context.get('venue_name'):
                bits.append('venue')
            if context.get('standings'):
                bits.append('standings')
            if context.get('group'):
                bits.append('group')
            context_components = tuple(bits)

        return MatchPrediction(
            home=home,
            away=away,
            elo_diff=elo_diff,
            expected_goals_home=λ_home,
            expected_goals_away=λ_away,
            raw_expected_score=raw_expected_score,
            exec_expected_score=exec_expected_score,
            raw_prob_home=raw_prob_home,
            raw_prob_draw=raw_prob_draw,
            raw_prob_away=raw_prob_away,
            exec_prob_home=exec_prob_home,
            exec_prob_draw=exec_prob_draw,
            exec_prob_away=exec_prob_away,
            exec_fair_odds_home=fair_home,
            exec_fair_odds_draw=fair_draw,
            exec_fair_odds_away=fair_away,
            score_matrix=score_matrix,
            full_score_matrix=score_dict,
            over_under=over_under,
            btts=btts,
            total_goals_dist=total_goals,
            model_version=STRATEGY_VERSION,
            probability_layer="raw+exec",
            context_applied=context_applied,
            context_components=context_components,
            identity_resolution_mode="strict" if self.strict_team_lookup else "fallback",
        )

    # ------------------------------------------------------------------
    # Derived markets
    # ------------------------------------------------------------------

    def asian_handicap_prob(self, home: str, away: str, handicap: float,
                            neutral_venue: bool = True) -> Tuple[float, float, float]:
        """
        Asian handicap probabilities for any handicap level.

        handicap is from home team perspective:
          -0.5 → home gives half goal (home must win)
          +0.5 → home gets half goal (home wins or draws)
           0.0 → draw-no-bet (push on draw)
          -1.0 → home gives full goal
          +1.0 → home gets full goal

        Returns (home_covers, push, away_covers).
        """
        λ_home, λ_away, _ = self.expected_goals(home, away, neutral_venue)
        score_dict = self._score_distribution(λ_home, λ_away)
        return self._handicap_from_distribution(score_dict, handicap)

    @staticmethod
    def _handicap_from_distribution(score_dict: Dict[Tuple[int, int], float],
                                    handicap: float) -> Tuple[float, float, float]:
        """Return (home_covers, push, away_covers) from a normalized score distribution."""
        h_cover = 0.0
        push = 0.0
        total = 0.0
        for (h, a), p in score_dict.items():
            total += p
            margin = h - a + handicap
            if margin > 0:
                h_cover += p
            elif abs(margin) < 1e-12:
                push += p

        if total <= 0:
            return (0.0, 0.0, 1.0)

        h_cover /= total
        push /= total
        a_cover = max(0.0, 1.0 - h_cover - push)
        return (h_cover, push, a_cover)

    def handicap_3way_prob(self, home: str, away: str, handicap: float,
                           neutral_venue: bool = True) -> Tuple[float, float, float]:
        """
        竞彩让球胜平负 / three-way handicap probabilities.

        handicap is applied from home perspective:
          -3 means home score is adjusted by -3.
          +1 means home score is adjusted by +1.

        Returns (home_adjusted_win, adjusted_draw, home_adjusted_loss).
        """
        return self.asian_handicap_prob(home, away, handicap, neutral_venue)

    def over_under_prob(self, home: str, away: str, threshold: float,
                        neutral_venue: bool = True) -> Tuple[float, float]:
        """
        Over/Under probability for any threshold.
        Returns (over_prob, under_prob).
        """
        λ_home, λ_away, _ = self.expected_goals(home, away, neutral_venue)
        score_dict = self._score_distribution(λ_home, λ_away)
        over_p = sum(p for (h, a), p in score_dict.items() if h + a > threshold)
        return (over_p, 1.0 - over_p)

    def btts_prob(self, home: str, away: str,
                  neutral_venue: bool = True) -> Tuple[float, float]:
        """BTTS Yes/No probability."""
        λ_home, λ_away, _ = self.expected_goals(home, away, neutral_venue)
        score_dict = self._score_distribution(λ_home, λ_away)
        yes_p = sum(p for (h, a), p in score_dict.items() if h > 0 and a > 0)
        return (yes_p, 1.0 - yes_p)

    # ------------------------------------------------------------------
    # Utility
    # ------------------------------------------------------------------

    def most_likely_score(self, home: str, away: str) -> Tuple[Tuple[int, int], float]:
        """Return ((h_goals, a_goals), probability) for the most likely score."""
        pred = self.predict_match(home, away)
        if pred.score_matrix:
            best_key = max(pred.score_matrix.items(), key=lambda x: x[1])
            h_str, a_str = best_key[0].split('-')
            return (int(h_str), int(a_str)), best_key[1]
        return (1, 0), 0.12

    def update_elo(self, home: str, away: str, result: str,
                   neutral_venue: bool = True, k_factor: float = 20.0):
        """
        Update ELO ratings in-place after a match result.

        result: 'home', 'draw', or 'away'
        """
        home_key = self._resolve_team_key(home, strict=False)
        away_key = self._resolve_team_key(away, strict=False)
        elo_home = self.get_elo(home)
        elo_away = self.get_elo(away)

        # Effective diff
        home_adv = 0
        if not neutral_venue:
            home_adv += self.HOME_ADVANTAGE_ELO
        effective_diff = elo_home - elo_away + home_adv
        expected = 1.0 / (1.0 + math.pow(10, -effective_diff / self.ELO_SCALE))

        if result == 'home':
            actual = 1.0
        elif result == 'draw':
            actual = 0.5
        else:
            actual = 0.0

        delta = k_factor * (actual - expected)

        if home_key and home_key in self.teams:
            self.teams[home_key]['elo'] += delta
        if away_key and away_key in self.teams:
            self.teams[away_key]['elo'] -= delta


# ---------------------------------------------------------------------------
# Demo
# ---------------------------------------------------------------------------

def main():
    """Quick test of the Poisson predictor."""
    p = PoissonPredictor()

    print("=" * 70)
    print("  POISSON PREDICTOR v3 — Full Market Analysis")
    print("=" * 70)
    print()

    test_matches = [
        ('Mexico', 'South Africa', 1.34, 3.92, 7.85),
        ('Brazil', 'Morocco', 1.53, 3.50, 5.25),
        ('England', 'Croatia', 1.55, 3.40, 5.25),
        ('Argentina', 'Algeria', 1.28, 4.25, 8.90),
        ('Germany', 'Curacao', 1.94, 4.60, 2.52),
        ('Spain', 'CapeVerde', 1.10, 6.50, 15.00),
    ]

    for home, away, oh, od, oa in test_matches:
        pred = p.predict_match(home, away)

        print(f"⚽ {home} vs {away}")
        print(f"   ELO diff: {pred.elo_diff:+.0f}  |  "
              f"λ_home={pred.expected_goals_home:.2f}  λ_away={pred.expected_goals_away:.2f}")
        print(f"   1X2 model:  {pred.prob_home:.1%} / {pred.prob_draw:.1%} / {pred.prob_away:.1%}")
        print(f"   1X2 market: {1/oh:.1%} / {1/od:.1%} / {1/oa:.1%} (implied)")

        # Value check
        edges = {
            f"{home} W": pred.prob_home * oh - 1,
            "Draw": pred.prob_draw * od - 1,
            f"{away} W": pred.prob_away * oa - 1,
        }
        best = max(edges, key=edges.get)
        print(f"   Best bet: {best} (edge: {edges[best]:+.1%})")

        # Most likely score
        score, prob = pred.most_likely_score()
        print(f"   Most likely score: {score} ({prob:.1%})")

        # Over/Under
        ou_2_5 = pred.over_under[2.5]
        print(f"   Over 2.5: {ou_2_5[0]:.1%} | Under 2.5: {ou_2_5[1]:.1%}")

        # BTTS
        btts_y, btts_n = pred.btts
        print(f"   BTTS Yes: {btts_y:.1%} | BTTS No: {btts_n:.1%}")

        # Asian handicap -0.5
        ah_home, ah_push, ah_away = p.asian_handicap_prob(home, away, -0.5)
        print(f"   AH -0.5: Home={ah_home:.1%} | Away={ah_away:.1%}")

        print()


if __name__ == '__main__':
    main()
