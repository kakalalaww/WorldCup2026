"""
Portfolio optimizer for same-day betting selection.

Replaces pure greedy edge sorting with correlation-aware selection.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Tuple


@dataclass
class PortfolioSelection:
    selected: List
    rejected: List[Tuple[object, str]]
    total_stake: float
    total_score: float


class PortfolioOptimizer:
    def __init__(self, bankroll, max_match_pct: float = 0.15):
        self.bankroll = bankroll
        self.max_match_pct = max_match_pct

    @staticmethod
    def _same_direction_penalty(a, b) -> float:
        if a.match != b.match:
            return 0.0
        if a.bet_type == b.bet_type:
            return 0.28
        if a.market == b.market:
            return 0.20
        return 0.10

    @staticmethod
    def _team_overlap_penalty(a, b) -> float:
        if a.match == b.match:
            return 0.0
        teams_a = set(a.match.split(' vs '))
        teams_b = set(b.match.split(' vs '))
        if teams_a & teams_b:
            return 0.10
        return 0.0

    @staticmethod
    def _longshot_cluster_penalty(a, b) -> float:
        if a.odds >= 4.0 and b.odds >= 4.0:
            return 0.08
        return 0.0

    def _pair_penalty(self, candidate, selected: List) -> float:
        penalty = 0.0
        for existing in selected:
            penalty += self._same_direction_penalty(candidate, existing)
            penalty += self._team_overlap_penalty(candidate, existing)
            penalty += self._longshot_cluster_penalty(candidate, existing)
        return penalty

    def optimize(self, candidates: List, daily_limit: float) -> PortfolioSelection:
        ranked = sorted(
            candidates,
            key=lambda vb: (
                vb.raw_details.get('decision_score', 0.0),
                vb.edge,
                vb.recommended_stake,
            ),
            reverse=True,
        )

        selected: List = []
        rejected: List[Tuple[object, str]] = []
        total_stake = 0.0
        total_score = 0.0
        match_exposure: Dict[str, float] = {}
        max_per_match = self.bankroll.current_capital * self.max_match_pct

        for vb in ranked:
            if total_stake >= daily_limit - self.bankroll.MIN_BET:
                rejected.append((vb, 'daily exposure exhausted'))
                continue
            if vb.raw_details.get('decision_action') == 'reject':
                rejected.append((vb, vb.raw_details.get('reject_reason', 'decision rejected')))
                continue

            pair_penalty = self._pair_penalty(vb, selected)
            effective_score = vb.raw_details.get('decision_score', 0.0) - pair_penalty
            # v4.2: Threshold lowered from 0.42→0.30. Old threshold excluded all
            # C-grade bets (score 0.36-0.56) because minimum correlation penalty
            # (0.08) pushed them below 0.42. New threshold uses 55% of base score
            # so C-grade bets can survive mild penalties but not heavy clustering.
            min_effective = vb.raw_details.get('decision_score', 0.0) * 0.55
            threshold = max(0.30, min_effective)
            if effective_score < threshold:
                rejected.append((vb, f'portfolio correlation penalty too high ({pair_penalty:.2f})'))
                continue

            remaining = daily_limit - total_stake
            match_remaining = max_per_match - match_exposure.get(vb.match, 0.0)
            effective_stake = min(vb.recommended_stake, remaining, match_remaining)
            if effective_stake < self.bankroll.MIN_BET:
                rejected.append((vb, 'stake below minimum after portfolio limits'))
                continue

            if effective_stake < vb.recommended_stake:
                vb.recommended_stake = effective_stake
                vb.raw_details['portfolio_trimmed'] = True

            vb.raw_details['portfolio_penalty'] = pair_penalty
            vb.raw_details['portfolio_effective_score'] = effective_score
            selected.append(vb)
            total_stake += effective_stake
            total_score += effective_score
            match_exposure[vb.match] = match_exposure.get(vb.match, 0.0) + effective_stake

        return PortfolioSelection(
            selected=selected,
            rejected=rejected,
            total_stake=total_stake,
            total_score=total_score,
        )
