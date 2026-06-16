"""
Live Sporttery odds adapter — v5 (uses shared core module).

All CN_TO_EN lookups and HTTP fetching are delegated to src/core.py.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, Iterable, List, Optional

from core import (
    CN_TO_EN, UnknownTeamError, get_team_registry, http_get, normalize_team_name,
    JC_SIMPLE, JC_RESULTS, CACHE_JC_SIMPLE, CACHE_JC_RESULTS,
    UA_DESKTOP, TTL_ODDS, TTL_RESULTS,
)
from odds_history import OddsTracker
from predictor import PoissonPredictor


WORLD_CUP_LEAGUE_KEYWORDS = ("世界杯", "world cup", "fifa world cup")


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------

@dataclass
class LiveMatch:
    date: str
    match_time: str
    lottery_id: str
    home: str
    away: str
    home_chs: str
    away_chs: str
    league: str
    goal: int
    spf_odds: Optional[Dict[str, float]]
    rspf_odds: Optional[Dict[str, float]]
    single_spf: bool
    single_rqspf: bool
    raw: Dict = field(default_factory=dict)

    @property
    def match_name(self) -> str:
        return f"{self.home} vs {self.away}"

    def to_match_dict(self, include_spf: bool = True,
                      include_rspf: bool = True) -> Dict:
        out = {
            "date": self.date,
            "time": self.match_time,
            "home": self.home,
            "away": self.away,
            "lottery_id": self.lottery_id,
            "goal": self.goal,
            "single_spf": self.single_spf,
            "single_rqspf": self.single_rqspf,
            "source": "live",
        }
        if include_spf and self.spf_odds:
            out["odds"] = self.spf_odds
        if include_rspf and self.rspf_odds:
            out["rspf"] = self.rspf_odds
        return out


@dataclass
class LiveResult:
    match_id: int
    lottery_id: str
    date: str
    match_time: str
    home: str
    away: str
    home_chs: str
    away_chs: str
    home_score: int
    away_score: int
    home_half_score: int
    away_half_score: int
    goal: int
    spf_result: str
    spf_sp: float
    rqspf_result: str
    rqspf_sp: float
    bf_result: str
    bf_sp: float
    jq_result: str
    jq_sp: float
    bqc_result: str
    bqc_sp: float
    finished_at: str
    raw: Dict = field(default_factory=dict)

    @property
    def match_name(self) -> str:
        return f"{self.home} vs {self.away}"

    @property
    def is_home_win(self) -> bool:
        return self.spf_result == "胜"

    @property
    def is_draw(self) -> bool:
        return self.spf_result == "平"

    @property
    def is_away_win(self) -> bool:
        return self.spf_result == "负"

    @property
    def full_score(self) -> str:
        return f"{self.home_score}-{self.away_score}"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _parse_date(match_time: str, fallback: str = "") -> str:
    if fallback:
        return fallback.split()[0]
    if match_time:
        try:
            return datetime.fromisoformat(match_time).date().isoformat()
        except ValueError:
            pass
    return ""


def _float_or_none(v) -> Optional[float]:
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _odds_or_none(raw: Dict, keys: Iterable[str], names: Iterable[str]) -> Optional[Dict[str, float]]:
    values = [_float_or_none(raw.get(k)) for k in keys]
    if any(v is None or v <= 1.0 for v in values):
        return None
    return dict(zip(names, values))


# ---------------------------------------------------------------------------
# Fetching & parsing
# ---------------------------------------------------------------------------

def fetch_live_payload(cache_path: str = CACHE_JC_SIMPLE) -> Dict:
    return http_get(JC_SIMPLE, user_agent=UA_DESKTOP,
                    cache_path=cache_path, cache_ttl=TTL_ODDS)


def load_live_payload(path: str = CACHE_JC_SIMPLE) -> Dict:
    if not os.path.exists(path) and os.path.exists("live_odds_latest.json"):
        path = "live_odds_latest.json"
    with open(path, "r", encoding="utf-8-sig") as f:
        return json.load(f)


def parse_live_payload(payload: Dict, predictor: Optional[PoissonPredictor] = None) -> List[LiveMatch]:
    if payload.get("code") not in (0, "0", None):
        raise ValueError(f"Live API returned non-success code: {payload.get('code')}")

    matches: List[LiveMatch] = []
    for day in payload.get("data", []):
        fallback_date = day.get("dateFormat", "")
        for raw in day.get("list", []):
            home_chs = raw.get("homeChs", "")
            away_chs = raw.get("awayChs", "")
            match_time = raw.get("matchTime", "")
            home = CN_TO_EN.get(home_chs, home_chs)
            away = CN_TO_EN.get(away_chs, away_chs)
            try:
                home = normalize_team_name(home, strict=True)
                away = normalize_team_name(away, strict=True)
            except UnknownTeamError as exc:
                if predictor is not None:
                    predictor.quarantine_identity_issue(
                        source="live_api.parse_live_payload",
                        raw_home=home_chs,
                        raw_away=away_chs,
                        translated_home=home,
                        translated_away=away,
                        reason=str(exc),
                        raw=raw,
                    )
                continue

            spf = _odds_or_none(
                raw,
                ("spfWinFoot", "spfEqualFoot", "spfLoseFoot"),
                ("home", "draw", "away"),
            )
            rspf = _odds_or_none(
                raw,
                ("rspfWinFoot", "rspfEqualFoot", "rspfLoseFoot"),
                ("home", "draw", "away"),
            )

            matches.append(LiveMatch(
                date=_parse_date(match_time, fallback_date),
                match_time=match_time,
                lottery_id=str(raw.get("lotteryId", "")),
                home=home,
                away=away,
                home_chs=home_chs,
                away_chs=away_chs,
                league=str(raw.get("leagueChs", "")),
                goal=int(raw.get("goalFoot") or 0),
                spf_odds=spf,
                rspf_odds=rspf,
                single_spf=bool(raw.get("singleSpfFoot")),
                single_rqspf=bool(raw.get("singleRqspfFoot")),
                raw=raw,
            ))
    return matches


def _load_known_teams(teams_path: str = "data/teams.json") -> set:
    try:
        registry = get_team_registry(teams_path)
        known = set(registry.known_team_ids())
        known.update(record.storage_key for record in registry.records.values())
        return known
    except (FileNotFoundError, json.JSONDecodeError, OSError, ValueError):
        pass
    return set()


def filter_world_cup_matches(matches: List[LiveMatch],
                             teams_path: str = "data/teams.json") -> List[LiveMatch]:
    known_teams = _load_known_teams(teams_path)
    filtered: List[LiveMatch] = []
    for m in matches:
        league = (m.league or "").strip().lower()
        if not any(keyword in league for keyword in WORLD_CUP_LEAGUE_KEYWORDS):
            continue
        if known_teams and (m.home not in known_teams or m.away not in known_teams):
            continue
        filtered.append(m)
    return filtered


def get_live_matches(refresh: bool = True,
                     cache_path: str = CACHE_JC_SIMPLE,
                     *,
                     world_cup_only: bool = True,
                     teams_path: str = "data/teams.json",
                     record_history: bool = True,
                     predictor: Optional[PoissonPredictor] = None) -> List[LiveMatch]:
    if refresh:
        payload = fetch_live_payload(cache_path=cache_path)
    else:
        payload = load_live_payload(cache_path)
    matches = parse_live_payload(payload, predictor=predictor)
    if world_cup_only:
        matches = filter_world_cup_matches(matches, teams_path=teams_path)
    if record_history and refresh:
        _record_odds_history(matches)
    return matches


def _record_odds_history(matches: List[LiveMatch]):
    try:
        tracker = OddsTracker()
        tracker.record_batch(matches)
    except Exception:
        pass  # Never let odds recording crash the main flow


def live_matches_to_analyzer_matches(matches: List[LiveMatch],
                                     include_non_single: bool = False,
                                     include_spf: bool = True,
                                     include_rspf: bool = True) -> List[Dict]:
    out = []
    for m in matches:
        can_use_spf = bool(include_spf and m.spf_odds and (include_non_single or m.single_spf))
        can_use_rspf = bool(include_rspf and m.rspf_odds and (include_non_single or m.single_rqspf))
        if can_use_spf or can_use_rspf:
            out.append(m.to_match_dict(include_spf=can_use_spf, include_rspf=can_use_rspf))
    return out


def find_live_match(matches: List[LiveMatch], home: str, away: str) -> Optional[LiveMatch]:
    for m in matches:
        if m.home == home and m.away == away:
            return m
    return None


# ---------------------------------------------------------------------------
# Results fetching
# ---------------------------------------------------------------------------

def fetch_live_results(cache_path: str = CACHE_JC_RESULTS) -> List[LiveResult]:
    payload = http_get(JC_RESULTS, user_agent=UA_DESKTOP,
                       cache_path=cache_path, cache_ttl=TTL_RESULTS)
    if payload.get("code") == -1:
        raise RuntimeError(f"Results API unreachable: {payload.get('error', 'unknown')}")
    return parse_live_results(payload)


def load_live_results(path: str = CACHE_JC_RESULTS) -> List[LiveResult]:
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8-sig") as f:
        payload = json.load(f)
    return parse_live_results(payload)


def parse_live_results(payload: Dict, predictor: Optional[PoissonPredictor] = None) -> List[LiveResult]:
    if payload.get("code") not in (0, "0", None):
        raise ValueError(f"Results API returned non-success code: {payload.get('code')}")

    results: List[LiveResult] = []
    for raw in payload.get("data", []):
        if not raw.get("matchFinishedUpdateDate"):
            continue

        home_chs = raw.get("hometeamchs", "")
        away_chs = raw.get("awayteamchs", "")
        home = CN_TO_EN.get(home_chs, home_chs)
        away = CN_TO_EN.get(away_chs, away_chs)
        try:
            home = normalize_team_name(home, strict=True)
            away = normalize_team_name(away, strict=True)
        except UnknownTeamError as exc:
            if predictor is not None:
                predictor.quarantine_identity_issue(
                    source="live_api.parse_live_results",
                    raw_home=home_chs,
                    raw_away=away_chs,
                    translated_home=home,
                    translated_away=away,
                    reason=str(exc),
                    raw=raw,
                )
            continue

        try:
            goal = int(raw.get("goal", "0").lstrip("+"))
        except (ValueError, AttributeError):
            goal = 0

        results.append(LiveResult(
            match_id=int(raw.get("matchid", 0)),
            lottery_id=str(raw.get("lotteryid", "")),
            date="",
            match_time=raw.get("matchtime", ""),
            home=home,
            away=away,
            home_chs=home_chs,
            away_chs=away_chs,
            home_score=int(raw.get("homescore", 0) or 0),
            away_score=int(raw.get("awayscore", 0) or 0),
            home_half_score=int(raw.get("homehalfscore", 0) or 0),
            away_half_score=int(raw.get("awayhalfscore", 0) or 0),
            goal=goal,
            spf_result=str(raw.get("spf_result", "")),
            spf_sp=float(raw.get("spf_sp", 0) or 0),
            rqspf_result=str(raw.get("rqspf_result", "")),
            rqspf_sp=float(raw.get("rqspf_sp", 0) or 0),
            bf_result=str(raw.get("bf_result", "")),
            bf_sp=float(raw.get("bf_sp", 0) or 0),
            jq_result=str(raw.get("jq_result", "")),
            jq_sp=float(raw.get("jq_sp", 0) or 0),
            bqc_result=str(raw.get("bqc_result", "")),
            bqc_sp=float(raw.get("bqc_sp", 0) or 0),
            finished_at=raw.get("matchFinishedUpdateDate", ""),
            raw=raw,
        ))
    return results


def map_results_to_bets(results: List[LiveResult], bets: List[Dict]) -> Dict[str, LiveResult]:
    mapping: Dict[str, LiveResult] = {}
    for r in results:
        mapping[r.match_name] = r
    return mapping
