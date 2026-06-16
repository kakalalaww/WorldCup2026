"""
Single source of truth for finished match results.

This module unifies:
  1. 竞彩 GetMatchsResult
  2. 竞彩 GetTraditionaMatchs bridge scores
  3. manual cache file
  4. embedded known results

All callers should consume this module rather than re-implementing fallback logic.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional

from core import (
    JC_TRADITIONAL,
    UA_DESKTOP,
    http_get,
    make_match_key,
    normalize_team_name,
    read_json_file,
    translate_team,
    write_json_atomically,
)
from live_api import LiveResult, fetch_live_results


SCHEMA_VERSION = "v2"
CACHE_PATH = "data/live/known_results.json"
GENERATED_BY = "result_store"

SOURCE_PRIORITY = {
    "jingcai_api": 1,
    "jingcai_traditional_bridge": 2,
    "manual_cache": 3,
    "known_results": 4,
}


KNOWN_RESULTS: Dict[str, dict] = {
    "Mexico vs SouthAfrica": {"hs": 2, "aws": 0, "date": "2026-06-12", "goal": 0},
    "SouthKorea vs Czechia": {"hs": 2, "aws": 1, "date": "2026-06-12", "goal": 0},
    "Canada vs BosniaHerzegovina": {"hs": 1, "aws": 1, "date": "2026-06-12", "goal": 0},
    "USA vs Paraguay": {"hs": 4, "aws": 1, "date": "2026-06-13", "goal": -1},
    "Qatar vs Switzerland": {"hs": 1, "aws": 1, "date": "2026-06-13", "goal": 1},
    "Brazil vs Morocco": {"hs": 1, "aws": 1, "date": "2026-06-14", "goal": 0},
    "Scotland vs Haiti": {"hs": 1, "aws": 0, "date": "2026-06-14", "goal": -1},
    "Australia vs Turkiye": {"hs": 2, "aws": 0, "date": "2026-06-13", "goal": 0},
    "Germany vs Curacao": {"hs": 7, "aws": 1, "date": "2026-06-14", "goal": -3},
    "IvoryCoast vs Ecuador": {"hs": 1, "aws": 0, "date": "2026-06-14", "goal": 0},
    "Netherlands vs Japan": {"hs": 2, "aws": 2, "date": "2026-06-14", "goal": 0},
    "Sweden vs Tunisia": {"hs": 5, "aws": 1, "date": "2026-06-14", "goal": -1},
    "Spain vs CapeVerde": {"hs": 0, "aws": 0, "date": "2026-06-15", "goal": -1},
    "Belgium vs Egypt": {"hs": 1, "aws": 1, "date": "2026-06-15", "goal": 0},
    "SaudiArabia vs Uruguay": {"hs": 1, "aws": 1, "date": "2026-06-15", "goal": 1},
    "Iran vs NewZealand": {"hs": None, "aws": None, "date": "2026-06-16", "goal": 0, "pending": True},
}


def _spf_from_score(home: int, away: int) -> str:
    if home > away:
        return "胜"
    if home == away:
        return "平"
    return "负"


def _rqspf_from_score(home: int, away: int, goal: Optional[int]) -> str:
    if goal is None:
        return ""
    adjusted_home = home + goal
    if adjusted_home > away:
        return "胜"
    if adjusted_home == away:
        return "平"
    return "负"


@dataclass
class ResultRecord:
    match_key: str
    home: str
    away: str
    home_score: int
    away_score: int
    date: str = ""
    goal: Optional[int] = None
    half_score: str = ""
    home_half_score: int = 0
    away_half_score: int = 0
    lottery_id: str = ""
    match_id: int = 0
    source: str = "known_results"
    source_priority: int = 99
    fetched_at: str = ""
    freshness_seconds: Optional[int] = None
    bridge_used: bool = False
    spf_result: str = ""
    rqspf_result: str = ""
    bf_result: str = ""
    jq_result: str = ""
    bqc_result: str = ""
    finished_at: str = ""
    raw: Dict[str, Any] = field(default_factory=dict)

    def to_live_result(self) -> LiveResult:
        return LiveResult(
            match_id=self.match_id,
            lottery_id=self.lottery_id,
            date=self.date,
            match_time="",
            home=self.home,
            away=self.away,
            home_chs=str(self.raw.get("home_chs", "")),
            away_chs=str(self.raw.get("away_chs", "")),
            home_score=self.home_score,
            away_score=self.away_score,
            home_half_score=self.home_half_score,
            away_half_score=self.away_half_score,
            goal=int(self.goal or 0),
            spf_result=self.spf_result or _spf_from_score(self.home_score, self.away_score),
            spf_sp=float(self.raw.get("spf_sp", 0.0) or 0.0),
            rqspf_result=self.rqspf_result or _rqspf_from_score(self.home_score, self.away_score, self.goal),
            rqspf_sp=float(self.raw.get("rqspf_sp", 0.0) or 0.0),
            bf_result=self.bf_result or f"{self.home_score}:{self.away_score}",
            bf_sp=float(self.raw.get("bf_sp", 0.0) or 0.0),
            jq_result=self.jq_result or str(self.home_score + self.away_score),
            jq_sp=float(self.raw.get("jq_sp", 0.0) or 0.0),
            bqc_result=self.bqc_result,
            bqc_sp=float(self.raw.get("bqc_sp", 0.0) or 0.0),
            finished_at=self.finished_at or self.date,
            raw={
                **dict(self.raw or {}),
                "source": self.source,
                "source_priority": self.source_priority,
                "bridge_used": self.bridge_used,
                "fetched_at": self.fetched_at,
                "freshness_seconds": self.freshness_seconds,
            },
        )

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "match_key": self.match_key,
            "match_name": self.match_key,
            "home": self.home,
            "away": self.away,
            "home_score": self.home_score,
            "away_score": self.away_score,
            "half_score": self.half_score,
            "date": self.date,
            "goal": self.goal,
            "lottery_id": self.lottery_id,
            "match_id": self.match_id,
            "source": self.source,
            "source_priority": self.source_priority,
            "fetched_at": self.fetched_at,
            "freshness_seconds": self.freshness_seconds,
            "bridge_used": self.bridge_used,
            "spf_result": self.spf_result,
            "rqspf_result": self.rqspf_result,
            "bf_result": self.bf_result,
            "jq_result": self.jq_result,
            "bqc_result": self.bqc_result,
        }


def _parse_half_score(half_score: str) -> tuple[int, int]:
    if not half_score:
        return 0, 0
    cleaned = half_score.replace(":", "-")
    parts = cleaned.split("-", 1)
    if len(parts) != 2:
        return 0, 0
    try:
        return int(parts[0]), int(parts[1])
    except ValueError:
        return 0, 0


def _coerce_goal(value: Any) -> Optional[int]:
    if value in (None, ""):
        return None
    try:
        if isinstance(value, str):
            value = value.strip()
            if not value:
                return None
            value = value.lstrip("+")
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _record_key(home: str, away: str) -> str:
    return make_match_key(home, away)


def _from_live_result(result: LiveResult, *, fetched_at: str) -> ResultRecord:
    half_score = f"{result.home_half_score}-{result.away_half_score}" if (
        result.home_half_score or result.away_half_score
    ) else ""
    return ResultRecord(
        match_key=result.match_name,
        home=result.home,
        away=result.away,
        home_score=result.home_score,
        away_score=result.away_score,
        date=result.date or (result.finished_at[:10] if result.finished_at else ""),
        goal=result.goal,
        half_score=half_score,
        home_half_score=result.home_half_score,
        away_half_score=result.away_half_score,
        lottery_id=result.lottery_id,
        match_id=result.match_id,
        source="jingcai_api",
        source_priority=SOURCE_PRIORITY["jingcai_api"],
        fetched_at=fetched_at,
        bridge_used=False,
        spf_result=result.spf_result,
        rqspf_result=result.rqspf_result,
        bf_result=result.bf_result,
        jq_result=result.jq_result,
        bqc_result=result.bqc_result,
        finished_at=result.finished_at,
        raw=dict(result.raw or {}),
    )


def _build_record(
    *,
    home: str,
    away: str,
    home_score: int,
    away_score: int,
    date: str = "",
    goal: Optional[int] = None,
    half_score: str = "",
    lottery_id: str = "",
    match_id: int = 0,
    source: str,
    fetched_at: str,
    bridge_used: bool = False,
    raw: Optional[Dict[str, Any]] = None,
    spf_result: str = "",
    rqspf_result: str = "",
) -> ResultRecord:
    home = normalize_team_name(home)
    away = normalize_team_name(away)
    hs_half, as_half = _parse_half_score(half_score)
    goal_int = _coerce_goal(goal)
    return ResultRecord(
        match_key=_record_key(home, away),
        home=home,
        away=away,
        home_score=int(home_score),
        away_score=int(away_score),
        date=date,
        goal=goal_int,
        half_score=half_score,
        home_half_score=hs_half,
        away_half_score=as_half,
        lottery_id=lottery_id,
        match_id=match_id,
        source=source,
        source_priority=SOURCE_PRIORITY[source],
        fetched_at=fetched_at,
        bridge_used=bridge_used,
        spf_result=spf_result or _spf_from_score(int(home_score), int(away_score)),
        rqspf_result=rqspf_result or _rqspf_from_score(int(home_score), int(away_score), goal_int),
        bf_result=f"{int(home_score)}:{int(away_score)}",
        jq_result=str(int(home_score) + int(away_score)),
        finished_at=date,
        raw=dict(raw or {}),
    )


def _embedded_known_results() -> List[ResultRecord]:
    fetched_at = datetime.now().isoformat(timespec="seconds")
    out: List[ResultRecord] = []
    for match_key, info in KNOWN_RESULTS.items():
        if info.get("pending"):
            continue
        if " vs " not in match_key:
            continue
        home, away = match_key.split(" vs ", 1)
        out.append(_build_record(
            home=home,
            away=away,
            home_score=int(info["hs"]),
            away_score=int(info["aws"]),
            date=str(info.get("date", "")),
            goal=_coerce_goal(info.get("goal")),
            source="known_results",
            fetched_at=fetched_at,
            raw={"seed": "embedded_known_results"},
        ))
    return out


def _load_manual_cache(path: str = CACHE_PATH) -> List[ResultRecord]:
    try:
        payload = read_json_file(path, default={}) or {}
    except Exception:
        payload = {}
    entries = payload.get("results", [])
    if not isinstance(entries, list):
        return []

    fetched_at = datetime.now().isoformat(timespec="seconds")
    out: List[ResultRecord] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        try:
            out.append(_build_record(
                home=str(entry["home"]),
                away=str(entry["away"]),
                home_score=int(entry["home_score"]),
                away_score=int(entry["away_score"]),
                date=str(entry.get("date", "")),
                goal=_coerce_goal(entry.get("goal")),
                source=str(entry.get("source", "manual_cache")),
                fetched_at=str(entry.get("fetched_at", fetched_at)),
                raw=entry,
            ))
        except (KeyError, TypeError, ValueError):
            continue
    return [record for record in out if record.source == "manual_cache"]


def save_manual_cache(results: Iterable[ResultRecord], path: str = CACHE_PATH) -> None:
    entries = []
    seen = set()
    for record in results:
        if record.source != "manual_cache":
            continue
        if record.match_key in seen:
            continue
        seen.add(record.match_key)
        entries.append({
            "home": record.home,
            "away": record.away,
            "home_score": record.home_score,
            "away_score": record.away_score,
            "date": record.date,
            "goal": record.goal,
            "source": "manual_cache",
            "fetched_at": record.fetched_at or datetime.now().isoformat(timespec="seconds"),
        })

    payload = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "generated_by": "result_store.save_manual_cache",
        "count": len(entries),
        "source_summary": [{"source": "manual_cache", "count": len(entries)}],
        "results": entries,
    }
    write_json_atomically(path, payload, backup=False)


def _fetch_api_records() -> List[ResultRecord]:
    fetched_at = datetime.now().isoformat(timespec="seconds")
    try:
        return [_from_live_result(item, fetched_at=fetched_at) for item in fetch_live_results()]
    except Exception:
        return []


def _fetch_traditional_bridge_records() -> List[ResultRecord]:
    fetched_at = datetime.now().isoformat(timespec="seconds")
    payload = http_get(JC_TRADITIONAL, user_agent=UA_DESKTOP)
    out: List[ResultRecord] = []
    for lottery in payload.get("data", []):
        for raw in lottery.get("matchlist", []):
            score = str(raw.get("czscore", "") or "").strip()
            if not score or ":" not in score:
                continue
            parts = score.split(":", 1)
            try:
                hs = int(parts[0])
                aws = int(parts[1])
            except ValueError:
                continue
            home = translate_team(str(raw.get("masterteamname", "")).strip())
            away = translate_team(str(raw.get("guestteamname", "")).strip())
            out.append(_build_record(
                home=home,
                away=away,
                home_score=hs,
                away_score=aws,
                date=str(raw.get("startTime", ""))[:10],
                half_score=str(raw.get("czhalfscore", "") or ""),
                lottery_id=str(raw.get("matchnum", "")),
                match_id=int(raw.get("infohubmatchid", 0) or 0),
                source="jingcai_traditional_bridge",
                fetched_at=fetched_at,
                bridge_used=True,
                raw={
                    "home_chs": str(raw.get("masterteamname", "")),
                    "away_chs": str(raw.get("guestteamname", "")),
                    "result": raw.get("result"),
                    "infohubmatchid": raw.get("infohubmatchid"),
                },
                spf_result=str(raw.get("result", "") or ""),
            ))
    return out


def _merge_by_priority(*groups: Iterable[ResultRecord]) -> List[ResultRecord]:
    merged: Dict[str, ResultRecord] = {}
    for group in groups:
        for record in group:
            existing = merged.get(record.match_key)
            if existing is None or record.source_priority < existing.source_priority:
                merged[record.match_key] = record
    return sorted(
        merged.values(),
        key=lambda item: (item.date or "", item.match_key, item.source_priority),
    )


def fetch_result_records_with_fallback(cache_path: str = CACHE_PATH) -> List[ResultRecord]:
    api_records = _fetch_api_records()
    bridge_records = _fetch_traditional_bridge_records()
    manual_records = _load_manual_cache(cache_path)
    known_records = _embedded_known_results()
    return _merge_by_priority(api_records, bridge_records, manual_records, known_records)


def fetch_live_results_with_fallback(cache_path: str = CACHE_PATH) -> List[LiveResult]:
    return [record.to_live_result() for record in fetch_result_records_with_fallback(cache_path)]


def add_manual_result(
    home: str,
    away: str,
    home_score: int,
    away_score: int,
    match_date: str = "",
    goal: int = 0,
    cache_path: str = CACHE_PATH,
) -> ResultRecord:
    fetched_at = datetime.now().isoformat(timespec="seconds")
    new_record = _build_record(
        home=home,
        away=away,
        home_score=home_score,
        away_score=away_score,
        date=match_date,
        goal=goal,
        source="manual_cache",
        fetched_at=fetched_at,
    )
    manual_records = [record for record in _load_manual_cache(cache_path) if record.match_key != new_record.match_key]
    manual_records.append(new_record)
    save_manual_cache(manual_records, cache_path)
    return new_record


__all__ = [
    "CACHE_PATH",
    "KNOWN_RESULTS",
    "SOURCE_PRIORITY",
    "ResultRecord",
    "add_manual_result",
    "fetch_live_results_with_fallback",
    "fetch_result_records_with_fallback",
    "save_manual_cache",
]
