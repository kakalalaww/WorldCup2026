"""
Results Fetcher — API + local fallback.

Problem: 竞彩 GetMatchsResult API only retains results for a few hours after
match completion. Once matches leave the "Selling" window, the API returns
empty data.

Current implementation provides:

  1. 竞彩 GetMatchsResult (fast, structured) — primary
  2. Local cache + hardcoded known results — automatic fallback
  3. Manual补录入口 add_manual_result() — usually fed by external/manual lookup

注意：本模块当前不直接调用 WebSearch。文档已收口到实际实现能力。
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from typing import Dict, List

try:
    from src.live_api import (
        LiveResult, fetch_live_results,
        normalize_team_name,
    )
    from src.core import write_json_atomically
except ImportError:
    from live_api import (
        LiveResult, fetch_live_results,
        normalize_team_name,
    )
    from core import write_json_atomically

CACHE_PATH = os.path.join("data", "live", "known_results.json")


# ---------------------------------------------------------------------------
# Manual results from WebSearch (pre-populated)
# Format: { "HomeEn vs AwayEn": {home_score, away_score, date, ...} }
# ---------------------------------------------------------------------------

KNOWN_RESULTS: Dict[str, dict] = {
    # === June 12 (Groups A-B) ===
    "Mexico vs South Africa":          {"hs": 2, "aws": 0, "date": "2026-06-12", "goal": 0},
    "South Korea vs Czechia":          {"hs": 2, "aws": 1, "date": "2026-06-12", "goal": 0},
    "Canada vs BosniaHerzegovina":     {"hs": 1, "aws": 1, "date": "2026-06-12", "goal": 0},
    "USA vs Paraguay":                 {"hs": 4, "aws": 1, "date": "2026-06-13", "goal": -1},
    "Qatar vs Switzerland":            {"hs": 1, "aws": 1, "date": "2026-06-13", "goal": 1},

    # === June 13-14 (Groups C-D) ===
    "Brazil vs Morocco":               {"hs": 1, "aws": 1, "date": "2026-06-14", "goal": 0},
    "Scotland vs Haiti":               {"hs": 1, "aws": 0, "date": "2026-06-14", "goal": -1},
    "Australia vs Turkiye":            {"hs": 2, "aws": 0, "date": "2026-06-13", "goal": 0},

    # === June 14 (Groups E-F) ===
    "Germany vs Curacao":              {"hs": 7, "aws": 1, "date": "2026-06-14", "goal": -3},
    "IvoryCoast vs Ecuador":           {"hs": 1, "aws": 0, "date": "2026-06-14", "goal": 0},
    "Netherlands vs Japan":            {"hs": 2, "aws": 2, "date": "2026-06-14", "goal": 0},
    "Sweden vs Tunisia":               {"hs": 5, "aws": 1, "date": "2026-06-14", "goal": -1},

    # === June 15 (Groups G-H) ===
    "Spain vs CapeVerde":              {"hs": 0, "aws": 0, "date": "2026-06-15", "goal": -1},
    "Belgium vs Egypt":                {"hs": 1, "aws": 1, "date": "2026-06-15", "goal": 0},
    "SaudiArabia vs Uruguay":          {"hs": 1, "aws": 1, "date": "2026-06-15", "goal": 1},
    "Iran vs NewZealand":              {"hs": None, "aws": None, "date": "2026-06-16", "goal": 0, "pending": True},

    # === June 16 (Groups A-D Round 2 begins) — TBD via WebSearch ===
}


def _spf_from_score(home: int, away: int) -> str:
    """Derive SPF result from score."""
    if home > away:
        return "胜"
    elif home == away:
        return "平"
    else:
        return "负"


def _rqspf_from_score(home: int, away: int, goal: int) -> str:
    """Derive RQSPF result (handicap-adjusted) from score."""
    adjusted_home = home + goal
    if adjusted_home > away:
        return "胜"
    elif adjusted_home == away:
        return "平"
    else:
        return "负"


def _build_live_result(
    home: str,
    away: str,
    home_score: int,
    away_score: int,
    match_date: str = "",
    goal: int = 0,
    match_id: int = 0,
    lottery_id: str = "",
) -> LiveResult:
    """Construct a LiveResult from minimal score data."""
    return LiveResult(
        match_id=match_id,
        lottery_id=lottery_id,
        date=match_date,
        match_time="",
        home=home,
        away=away,
        home_chs="",       # not available from WebSearch
        away_chs="",
        home_score=home_score,
        away_score=away_score,
        home_half_score=0,
        away_half_score=0,
        goal=goal,
        spf_result=_spf_from_score(home_score, away_score),
        spf_sp=0.0,
        rqspf_result=_rqspf_from_score(home_score, away_score, goal),
        rqspf_sp=0.0,
        bf_result=f"{home_score}:{away_score}",
        bf_sp=0.0,
        jq_result=str(home_score + away_score),
        jq_sp=0.0,
        bqc_result="",    # half-time result unknown
        bqc_sp=0.0,
        finished_at=match_date,
        raw={"source": "manual_cache"},
    )


def load_cached_results(path: str = CACHE_PATH) -> List[LiveResult]:
    """Load known results from local cache + hardcoded dict."""
    # Start with hardcoded known results
    results: List[LiveResult] = []
    matched_keys: set = set()

    for match_key, info in KNOWN_RESULTS.items():
        if info.get("pending"):
            continue  # skip matches not yet completed
        parts = match_key.split(" vs ")
        if len(parts) != 2:
            continue
        home, away = parts
        home = normalize_team_name(home)
        away = normalize_team_name(away)
        results.append(_build_live_result(
            home=home, away=away,
            home_score=info["hs"],
            away_score=info["aws"],
            match_date=info.get("date", ""),
            goal=info.get("goal", 0),
        ))
        results[-1].raw["source"] = "known_results"
        matched_keys.add(f"{home} vs {away}")  # use normalized key

    # Merge cache file (overrides/adds)
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                cached = json.load(f)
            for entry in cached.get("results", []):
                key = f"{entry['home']} vs {entry['away']}"
                if key not in matched_keys:
                    cached_result = _build_live_result(
                        home=entry["home"],
                        away=entry["away"],
                        home_score=entry["home_score"],
                        away_score=entry["away_score"],
                        match_date=entry.get("date", ""),
                        goal=entry.get("goal", 0),
                    )
                    cached_result.raw["source"] = entry.get("source", "manual_cache")
                    results.append(cached_result)
                    matched_keys.add(key)
        except Exception:
            pass

    return results


def save_cached_results(results: List[LiveResult], path: str = CACHE_PATH):
    """Persist results to cache file (deduplicated by match key)."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    entries = []
    seen = set()
    for r in results:
        if r.home_score is not None and r.away_score is not None:
            key = f"{r.home} vs {r.away}"
            if key not in seen:
                seen.add(key)
                entries.append({
                    "home": r.home,
                    "away": r.away,
                    "home_score": r.home_score,
                    "away_score": r.away_score,
                    "date": r.date or r.finished_at,
                    "goal": r.goal,
                    "source": (r.raw or {}).get("source", "manual_cache"),
                })
    payload = {
        "updated": datetime.now().isoformat(),
        "count": len(entries),
        "results": entries,
    }
    write_json_atomically(path, payload, backup=False)


def fetch_results_with_fallback(
    cache_path: str = CACHE_PATH,
) -> List[LiveResult]:
    """
    Multi-tier result fetching:
      1. Try 竞彩 GetMatchsResult API (live)
      2. Fall back to local cache (known_results.json + hardcoded KNOWN_RESULTS)

    Returns merged unique results (API results take priority over cache).
    """
    api_results: List[LiveResult] = []
    try:
        api_results = fetch_live_results()
        for result in api_results:
            result.raw = dict(result.raw or {})
            result.raw["source"] = "jingcai_api"
    except Exception:
        pass  # API unavailable, use cache

    cached = load_cached_results(cache_path)

    # Merge: API results take priority (by match_name key)
    api_keys = {r.match_name for r in api_results}
    merged = list(api_results)
    for cr in cached:
        if cr.match_name not in api_keys:
            merged.append(cr)

    # NOTE: We do NOT auto-save on fetch — the KNOWN_RESULTS dict is the
    # master source. Cache file is only updated via add_manual_result().

    return merged


def add_manual_result(
    home: str,
    away: str,
    home_score: int,
    away_score: int,
    match_date: str = "",
    goal: int = 0,
    cache_path: str = CACHE_PATH,
):
    """Add a manually-obtained result (e.g., from WebSearch) to the cache."""
    home = normalize_team_name(home)
    away = normalize_team_name(away)
    result = _build_live_result(home, away, home_score, away_score, match_date, goal)

    # Load existing, merge
    existing = load_cached_results(cache_path)
    existing = [r for r in existing if r.match_name != result.match_name]
    existing.append(result)
    save_cached_results(existing, cache_path)
    return result


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    import sys

    if "--dump" in sys.argv:
        results = load_cached_results()
        print(f"Known results: {len(results)}")
        for r in sorted(results, key=lambda x: x.date or ""):
            print(f"  {r.date or '???'} | {r.home} {r.home_score}-{r.away_score} {r.away} "
                  f"| SPF:{r.spf_result} | RQ({r.goal:+d}):{r.rqspf_result}")
    elif "--add" in sys.argv:
        # Usage: python results_fetcher.py --add "Home vs Away" 2 1 2026-06-16 0
        args = sys.argv
        idx = args.index("--add")
        match_key = args[idx + 1]
        hs = int(args[idx + 2])
        aws = int(args[idx + 3])
        date = args[idx + 4] if len(args) > idx + 4 else ""
        goal = int(args[idx + 5]) if len(args) > idx + 5 else 0
        parts = match_key.split(" vs ")
        add_manual_result(parts[0], parts[1], hs, aws, date, goal)
        print(f"Added: {match_key} {hs}-{aws}")
    else:
        # Test fetch
        results = fetch_results_with_fallback()
        print(f"Fetched {len(results)} results")
        for r in results:
            print(f"  {r.match_name} {r.home_score}-{r.away_score} "
                  f"SPF:{r.spf_result} RQSPF({r.goal:+d}):{r.rqspf_result}")
