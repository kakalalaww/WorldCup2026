"""
Unified Dual-API Integration — 竞彩 + 体彩官方 (v5)
==================================================
Combines data from 竞彩 API and 体彩官方 API into unified match objects.

All CN→EN translation, HTTP fetching, and caching delegated to src/core.py.

Usage:
    from unified_api import UnifiedAPI
    api = UnifiedAPI()
    matches = api.get_unified_matches()
    api.cross_validate_all()
    results = api.fetch_results_with_fallback()
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional

from core import (
    translate_team, normalize_team_name, make_match_key,
    http_get, UA_DESKTOP, UA_MOBILE, STRATEGY_VERSION,
    JC_SIMPLE, JC_SINGLE_PASS, JC_MATCHS, JC_RESULTS, JC_TRADITIONAL,
    ST_CALCULATOR,
    CACHE_JC_SIMPLE, CACHE_JC_RESULTS, CACHE_ST_CALCULATOR, CACHE_UNIFIED,
    TTL_ODDS, TTL_RESULTS, TTL_STATIC,
    write_json_atomically,
)


# ---------------------------------------------------------------------------
# Unified data model
# ---------------------------------------------------------------------------

@dataclass
class UnifiedOdds:
    market: str
    home: Optional[float] = None
    draw: Optional[float] = None
    away: Optional[float] = None
    goal_line: Optional[float] = None
    jingcai_source: Optional[str] = None
    sporttery_source: Optional[str] = None
    jingcai_odds: Optional[Dict] = None
    sporttery_odds: Optional[Dict] = None
    discrepancy_pct: float = 0.0
    score_map: Optional[Dict[str, float]] = None
    goals_map: Optional[Dict[int, float]] = None
    hafu_map: Optional[Dict[str, float]] = None


@dataclass
class UnifiedMatch:
    match_name: str
    home_en: str
    away_en: str
    home_cn: str
    away_cn: str
    jingcai_match_id: int = 0
    sporttery_match_id: int = 0
    lottery_id: str = ""
    match_time: str = ""
    match_date: str = ""
    cut_off_time: str = ""
    league: str = "世界杯"
    match_state: int = 0
    match_status_name: str = ""
    home_rank: str = ""
    away_rank: str = ""
    single_spf: bool = False
    single_rqspf: bool = False
    single_bf: bool = False
    single_jq: bool = False
    single_bqc: bool = False
    odds_spf: Optional[UnifiedOdds] = None
    odds_rspf: Optional[UnifiedOdds] = None
    odds_crs: Optional[UnifiedOdds] = None
    odds_ttg: Optional[UnifiedOdds] = None
    odds_hafu: Optional[UnifiedOdds] = None
    trend_spf: Dict[str, int] = field(default_factory=dict)
    trend_rspf: Dict[str, int] = field(default_factory=dict)
    home_score: Optional[int] = None
    away_score: Optional[int] = None
    home_half_score: Optional[int] = None
    away_half_score: Optional[int] = None
    spf_result: Optional[str] = None
    rqspf_result: Optional[str] = None
    bf_result: Optional[str] = None
    jq_result: Optional[str] = None
    bqc_result: Optional[str] = None
    data_sources: List[str] = field(default_factory=list)
    last_updated: str = ""
    _raw_jc_simple: Dict = field(default_factory=dict)
    _raw_jc_single: Dict = field(default_factory=dict)
    _raw_st_calc: Dict = field(default_factory=dict)

    @property
    def is_finished(self) -> bool:
        return self.match_state >= 10

    @property
    def is_live(self) -> bool:
        return 1 <= self.match_state < 10

    @property
    def full_score(self) -> Optional[str]:
        if self.home_score is not None and self.away_score is not None:
            return f"{self.home_score}-{self.away_score}"
        return None

    @property
    def display_name(self) -> str:
        return f"{self.home_en}({self.home_cn}) vs {self.away_en}({self.away_cn})"

    def summary(self) -> str:
        parts = [f"{self.lottery_id} {self.match_name}"]
        if self.odds_spf and self.odds_spf.home:
            parts.append(f"SPF:{self.odds_spf.home}/{self.odds_spf.draw}/{self.odds_spf.away}")
        if self.odds_rspf and self.odds_rspf.goal_line:
            parts.append(f"RSPF({self.odds_rspf.goal_line:+.0f})")
        if self.full_score:
            parts.append(f"FT:{self.full_score}")
        flags = []
        if self.single_spf:
            flags.append("单关")
        if flags:
            parts.append(",".join(flags))
        parts.append(f"src:{'+'.join(self.data_sources)}")
        return " | ".join(parts)


# ---------------------------------------------------------------------------
# Unified API Client
# ---------------------------------------------------------------------------

class UnifiedAPI:
    """Unified client that integrates all API sources."""

    def __init__(self):
        self._cache: Dict[str, Any] = {}
        self._matches: List[UnifiedMatch] = []
        self._match_index: Dict[str, UnifiedMatch] = {}

    # ==================================================================
    # Public API
    # ==================================================================

    def get_unified_matches(self, refresh: bool = True) -> List[UnifiedMatch]:
        if not refresh and self._matches:
            return self._matches

        jc_simple_data = self._fetch_jc_simple()
        jc_single_data = self._fetch_jc_single_pass()
        jc_matchs_data = self._fetch_jc_matchs()
        jc_trad_data = self._fetch_jc_traditional()
        st_calc_data = self._fetch_st_calculator()

        self._matches = self._merge_all(
            jc_simple_data, jc_single_data, jc_matchs_data,
            jc_trad_data, st_calc_data
        )

        self._match_index = {}
        for m in self._matches:
            self._match_index[m.match_name] = m
            if m.lottery_id:
                self._match_index[m.lottery_id] = m

        self._save_unified_cache()
        return self._matches

    def get_match(self, home: str, away: str) -> Optional[UnifiedMatch]:
        key = f"{home} vs {away}"
        if key not in self._match_index:
            self.get_unified_matches(refresh=False)
        return self._match_index.get(key)

    def cross_validate_all(self) -> Dict:
        matches = self.get_unified_matches()
        report = {
            "total_matches": len(matches),
            "sources_available": [],
            "matches_per_source": {},
            "validation": {"ok": 0, "discrepant": 0, "missing_spf": 0, "missing_rspf": 0},
            "details": [],
        }
        sources = set()
        for m in matches:
            for s in m.data_sources:
                sources.add(s)
                report["matches_per_source"][s] = report["matches_per_source"].get(s, 0) + 1
        report["sources_available"] = sorted(sources)

        for m in matches:
            detail = {
                "match": m.match_name,
                "lottery_id": m.lottery_id,
                "sources": m.data_sources,
                "single_spf": m.single_spf,
                "issues": [],
            }
            if m.odds_spf:
                jc = m.odds_spf.jingcai_odds or {}
                st = m.odds_spf.sporttery_odds or {}
                disc = m.odds_spf.discrepancy_pct
                if disc > 5.0:
                    detail["issues"].append(f"SPF偏差{disc:.1f}%: JC={jc} vs ST={st}")
                    report["validation"]["discrepant"] += 1
                else:
                    report["validation"]["ok"] += 1
            elif "jingcai_simple" in m.data_sources:
                report["validation"]["missing_spf"] += 1
                detail["issues"].append("SPF missing (deep handicap)")

            if m.odds_rspf and m.odds_rspf.discrepancy_pct > 5.0:
                detail["issues"].append(f"RSPF偏差{m.odds_rspf.discrepancy_pct:.1f}%")

            if detail["issues"]:
                report["details"].append(detail)

        return report

    def fetch_results_with_fallback(self) -> List[Dict]:
        results = []

        # Level 1: 竞彩 GetMatchsResult
        jc_results = self._fetch_jc_results_raw()
        if jc_results:
            for r in jc_results:
                results.append({
                    "match_name": self._resolve_match_name(
                        r.get("hometeamchs", ""), r.get("awayteamchs", "")),
                    "home_score": r.get("homescore"),
                    "away_score": r.get("awayscore"),
                    "half_score": f"{r.get('homehalfscore',0)}-{r.get('awayhalfscore',0)}",
                    "spf_result": r.get("spf_result"),
                    "rqspf_result": r.get("rqspf_result"),
                    "bf_result": r.get("bf_result"),
                    "jq_result": r.get("jq_result"),
                    "bqc_result": r.get("bqc_result"),
                    "lottery_id": r.get("lotteryid", ""),
                    "source": "jingcai_api",
                })

        # Level 2: GetTraditionaMatchs scores
        trad = self._fetch_jc_traditional()
        for lottery in trad.get("data", []):
            for m in lottery.get("matchlist", []):
                czscore = m.get("czscore", "")
                if czscore and czscore != "":
                    home_cn = m.get("masterteamname", "").strip()
                    away_cn = m.get("guestteamname", "").strip()
                    home_en = translate_team(home_cn)
                    away_en = translate_team(away_cn)
                    parts = czscore.split(":")
                    if len(parts) == 2:
                        results.append({
                            "match_name": make_match_key(home_en, away_en),
                            "home_score": int(parts[0]),
                            "away_score": int(parts[1]),
                            "half_score": m.get("czhalfscore", ""),
                            "spf_result": m.get("result"),
                            "infohub_match_id": m.get("infohubmatchid"),
                            "source": "jingcai_traditional",
                            "lottery_match_num": m.get("matchnum"),
                        })

        return results

    # ==================================================================
    # Data fetching (internal)
    # ==================================================================

    def _fetch_jc_simple(self) -> Dict:
        return http_get(JC_SIMPLE, user_agent=UA_DESKTOP,
                        cache_path=CACHE_JC_SIMPLE, cache_ttl=TTL_ODDS)

    def _fetch_jc_single_pass(self) -> Dict:
        return http_get(JC_SINGLE_PASS, user_agent=UA_DESKTOP, cache_ttl=TTL_ODDS)

    def _fetch_jc_matchs(self) -> Dict:
        return http_get(JC_MATCHS, user_agent=UA_DESKTOP, cache_ttl=TTL_STATIC)

    def _fetch_jc_results_raw(self) -> List[Dict]:
        raw = http_get(JC_RESULTS, user_agent=UA_DESKTOP,
                       cache_path=CACHE_JC_RESULTS, cache_ttl=TTL_RESULTS)
        return raw.get("data", [])

    def _fetch_jc_traditional(self) -> Dict:
        return http_get(JC_TRADITIONAL, user_agent=UA_DESKTOP, cache_ttl=TTL_RESULTS)

    def _fetch_st_calculator(self) -> Dict:
        return http_get(ST_CALCULATOR, user_agent=UA_MOBILE,
                        cache_path=CACHE_ST_CALCULATOR, cache_ttl=TTL_ODDS,
                        referer="https://m.sporttery.cn/mjc/jsq/zqspf/")

    # ==================================================================
    # Data merging
    # ==================================================================

    def _merge_all(self, jc_simple: Dict, jc_single: Dict, jc_matchs: Dict,
                   jc_trad: Dict, st_calc: Dict) -> List[UnifiedMatch]:
        merged = {}

        # --- Pass 1: 竞彩 GetSimpleMatchsAll ---
        for group in jc_simple.get("data", []):
            for raw in group.get("list", []):
                home_cn = raw.get("homeChs", "")
                away_cn = raw.get("awayChs", "")
                home_en = translate_team(home_cn)
                away_en = translate_team(away_cn)
                key = make_match_key(home_en, away_en)

                m = merged.get(key, UnifiedMatch(
                    match_name=key, home_en=home_en, away_en=away_en,
                    home_cn=home_cn, away_cn=away_cn))
                m.jingcai_match_id = raw.get("matchId", 0)
                m.lottery_id = raw.get("lotteryId", "")
                m.match_time = raw.get("matchTime", "")
                m.league = raw.get("leagueChs", "世界杯")
                m.home_rank = raw.get("homeRank", "")
                m.away_rank = raw.get("awayRank", "")
                m.match_state = raw.get("footMatchState", 0)
                m.data_sources.append("jingcai_simple")
                m._raw_jc_simple = raw
                m.single_spf = raw.get("singleSpfFoot", False)
                m.single_rqspf = raw.get("singleRqspfFoot", False)

                spf_h = raw.get("spfWinFoot")
                if spf_h is not None:
                    m.odds_spf = UnifiedOdds(
                        market="1X2",
                        home=float(spf_h),
                        draw=float(raw.get("spfEqualFoot", 0)),
                        away=float(raw.get("spfLoseFoot", 0)),
                        jingcai_source="GetSimpleMatchsAll",
                        jingcai_odds={"home": float(spf_h),
                                       "draw": float(raw.get("spfEqualFoot", 0)),
                                       "away": float(raw.get("spfLoseFoot", 0))},
                    )

                rspf_h = raw.get("rspfWinFoot")
                if rspf_h is not None:
                    goal = int(raw.get("goalFoot", 0))
                    m.odds_rspf = UnifiedOdds(
                        market="RSPF",
                        home=float(rspf_h),
                        draw=float(raw.get("rspfEqualFoot", 0)),
                        away=float(raw.get("rspfLoseFoot", 0)),
                        goal_line=float(goal),
                        jingcai_source="GetSimpleMatchsAll",
                        jingcai_odds={"home": float(rspf_h),
                                       "draw": float(raw.get("rspfEqualFoot", 0)),
                                       "away": float(raw.get("rspfLoseFoot", 0)),
                                       "goal": goal},
                    )
                merged[key] = m

        # --- Pass 2: 竞彩 GetSinglePassMatchs ---
        for group in jc_single.get("data", []):
            for raw in group.get("list", []):
                home_en = raw.get("homeEn", "")
                away_en = raw.get("awayEn", "")
                home_en = normalize_team_name(home_en)
                away_en = normalize_team_name(away_en)
                key = make_match_key(home_en, away_en)

                if key in merged:
                    m = merged[key]
                else:
                    m = UnifiedMatch(
                        match_name=key, home_en=home_en, away_en=away_en,
                        home_cn=raw.get("homeChs", ""), away_cn=raw.get("awayChs", ""))
                m.data_sources.append("jingcai_single_pass")
                m._raw_jc_single = raw
                m.cut_off_time = raw.get("cutoffTime", "") or ""
                m.match_date = (raw.get("matchTime", "")[:10] if raw.get("matchTime") else "")
                m.single_spf = m.single_spf or raw.get("singleSpfFoot", False)
                m.single_rqspf = m.single_rqspf or raw.get("singleRqspfFoot", False)
                m.single_bf = raw.get("singleBfFoot", False)
                m.single_jq = raw.get("singleJqFoot", False)
                m.single_bqc = raw.get("singleBqcFoot", False)

                def _t(v):
                    return {-1: "↓", 0: "→", 1: "↑"}.get(v, str(v))
                m.trend_spf = {
                    "home": _t(raw.get("spFtrend3", 0)),
                    "draw": _t(raw.get("spFtrend1", 0)),
                    "away": _t(raw.get("spFtrend0", 0)),
                }
                m.trend_rspf = {
                    "home": _t(raw.get("rspFtrend3", 0)),
                    "draw": _t(raw.get("rspFtrend1", 0)),
                    "away": _t(raw.get("rspFtrend0", 0)),
                    "goal": _t(raw.get("rspFtrendGoal", 0)),
                }
                merged[key] = m

        # --- Pass 3: 竞彩 GetMatchs ---
        for raw in jc_matchs.get("data", []):
            if not isinstance(raw, dict):
                continue
            home_en = raw.get("homeEn", "")
            away_en = raw.get("awayEn", "")
            if not home_en or not away_en:
                continue
            home_en = normalize_team_name(home_en)
            away_en = normalize_team_name(away_en)
            key = make_match_key(home_en, away_en)
            if key in merged:
                merged[key].match_state = raw.get("footMatchState", 0)
                merged[key].jingcai_match_id = raw.get("matchId", merged[key].jingcai_match_id)
                if "jingcai_matchs" not in merged[key].data_sources:
                    merged[key].data_sources.append("jingcai_matchs")
            else:
                home_cn = raw.get("homeChs", "")
                away_cn = raw.get("awayChs", "")
                m = UnifiedMatch(
                    match_name=key, home_en=home_en, away_en=away_en,
                    home_cn=home_cn, away_cn=away_cn)
                m.jingcai_match_id = raw.get("matchId", 0)
                m.lottery_id = raw.get("lotteryId", "")
                m.match_state = raw.get("footMatchState", 0)
                m.data_sources.append("jingcai_matchs")
                merged[key] = m

        # --- Pass 4: 体彩 getMatchCalculatorV1 ---
        val = st_calc.get("value", {})
        for day_block in val.get("matchInfoList", []):
            for raw in day_block.get("subMatchList", []):
                home_cn = raw.get("homeTeamAbbName", "")
                away_cn = raw.get("awayTeamAbbName", "")
                home_en = translate_team(home_cn)
                away_en = translate_team(away_cn)
                key = make_match_key(home_en, away_en)

                if key in merged:
                    m = merged[key]
                else:
                    m = UnifiedMatch(
                        match_name=key, home_en=home_en, away_en=away_en,
                        home_cn=home_cn, away_cn=away_cn)
                m.sporttery_match_id = raw.get("matchId", 0)
                m.match_status_name = raw.get("matchStatus", "")
                m.data_sources.append("sporttery_calculator")
                m._raw_st_calc = raw

                # SPF (HAD)
                had = raw.get("had", {})
                if had.get("h"):
                    st_spf = {"home": float(had["h"]), "draw": float(had["d"]), "away": float(had["a"])}
                    if m.odds_spf:
                        m.odds_spf.sporttery_source = "getMatchCalculatorV1"
                        m.odds_spf.sporttery_odds = st_spf
                        jc = m.odds_spf.jingcai_odds or {}
                        if jc:
                            diffs = []
                            for side in ["home", "draw", "away"]:
                                if jc.get(side) and st_spf.get(side):
                                    diffs.append(abs(jc[side] - st_spf[side]) / st_spf[side] * 100)
                            if diffs:
                                m.odds_spf.discrepancy_pct = max(diffs)
                    else:
                        m.odds_spf = UnifiedOdds(
                            market="1X2", home=st_spf["home"], draw=st_spf["draw"],
                            away=st_spf["away"], sporttery_source="getMatchCalculatorV1",
                            sporttery_odds=st_spf)

                # RSPF (HHAD)
                hhad = raw.get("hhad", {})
                if hhad.get("h"):
                    st_rspf = {
                        "home": float(hhad["h"]), "draw": float(hhad["d"]),
                        "away": float(hhad["a"]), "goal": float(hhad.get("goalLine", "0")),
                    }
                    if m.odds_rspf:
                        m.odds_rspf.sporttery_source = "getMatchCalculatorV1"
                        m.odds_rspf.sporttery_odds = st_rspf
                        jc = m.odds_rspf.jingcai_odds or {}
                        if jc:
                            diffs = []
                            for side in ["home", "draw", "away"]:
                                if jc.get(side) and st_rspf.get(side):
                                    diffs.append(abs(jc[side] - st_rspf[side]) / st_rspf[side] * 100)
                            if diffs:
                                m.odds_rspf.discrepancy_pct = max(diffs)
                    else:
                        m.odds_rspf = UnifiedOdds(
                            market="RSPF", home=st_rspf["home"], draw=st_rspf["draw"],
                            away=st_rspf["away"], goal_line=st_rspf["goal"],
                            sporttery_source="getMatchCalculatorV1", sporttery_odds=st_rspf)

                # CRS
                crs = raw.get("crs", {})
                score_map = {}
                for k, v in crs.items():
                    if k.startswith("s") and not k.endswith("f") and len(k) == 6:
                        try:
                            score_map[f"{int(k[1:3])}-{int(k[4:6])}"] = float(v)
                        except (ValueError, TypeError):
                            pass
                if score_map:
                    m.odds_crs = UnifiedOdds(market="CorrectScore", score_map=score_map,
                                             sporttery_source="getMatchCalculatorV1")

                # TTG
                ttg = raw.get("ttg", {})
                goals_map = {}
                for i in range(8):
                    val_s = ttg.get(f"s{i}")
                    if val_s:
                        try:
                            goals_map[i] = float(val_s)
                        except (ValueError, TypeError):
                            pass
                if goals_map:
                    m.odds_ttg = UnifiedOdds(market="TotalGoals", goals_map=goals_map,
                                             sporttery_source="getMatchCalculatorV1")

                # HAFU
                hafu = raw.get("hafu", {})
                hafu_map = {}
                hafu_labels = {
                    "hh": "胜胜", "hd": "胜平", "ha": "胜负",
                    "dh": "平胜", "dd": "平平", "da": "平负",
                    "ah": "负胜", "ad": "负平", "aa": "负负",
                }
                for code, label in hafu_labels.items():
                    if hafu.get(code):
                        try:
                            hafu_map[label] = float(hafu[code])
                        except (ValueError, TypeError):
                            pass
                if hafu_map:
                    m.odds_hafu = UnifiedOdds(market="HalfFull", hafu_map=hafu_map,
                                              sporttery_source="getMatchCalculatorV1")

                merged[key] = m

        # --- Pass 5: 竞彩 GetTraditionaMatchs (bridge + scores) ---
        for lottery in jc_trad.get("data", []):
            for raw in lottery.get("matchlist", []):
                sporttery_id = raw.get("infohubmatchid", "0")
                home_cn = raw.get("masterteamname", "").strip()
                away_cn = raw.get("guestteamname", "").strip()
                home_en = translate_team(home_cn)
                away_en = translate_team(away_cn)
                key = make_match_key(home_en, away_en)

                if key in merged:
                    m = merged[key]
                    if m.sporttery_match_id == 0 and sporttery_id != "0":
                        m.sporttery_match_id = int(sporttery_id)

                czscore = raw.get("czscore", "")
                if czscore and ":" in czscore and key in merged:
                    parts = czscore.split(":")
                    merged[key].home_score = int(parts[0])
                    merged[key].away_score = int(parts[1])
                    merged[key].spf_result = raw.get("result")
                    merged[key].data_sources.append("jingcai_traditional")

        # Post-process dates
        for m in merged.values():
            if m.match_time and not m.match_date:
                m.match_date = m.match_time[:10]

        return sorted(merged.values(), key=lambda m: m.match_time or "z")

    # ==================================================================
    # Utilities
    # ==================================================================

    def _resolve_match_name(self, home_cn: str, away_cn: str) -> str:
        home_en = translate_team(home_cn)
        away_en = translate_team(away_cn)
        return make_match_key(home_en, away_en)

    def _save_unified_cache(self) -> None:
        data = {
            "updated_at": datetime.now().isoformat(),
            "strategy_version": STRATEGY_VERSION,
            "total_matches": len(self._matches),
            "matches": [
                {
                    "match_name": m.match_name,
                    "home_en": m.home_en, "away_en": m.away_en,
                    "home_cn": m.home_cn, "away_cn": m.away_cn,
                    "jingcai_match_id": m.jingcai_match_id,
                    "sporttery_match_id": m.sporttery_match_id,
                    "lottery_id": m.lottery_id,
                    "match_time": m.match_time,
                    "match_state": m.match_state,
                    "match_status_name": m.match_status_name,
                    "single_spf": m.single_spf,
                    "single_rqspf": m.single_rqspf,
                    "single_bf": m.single_bf,
                    "single_jq": m.single_jq,
                    "single_bqc": m.single_bqc,
                    "spf": {"home": m.odds_spf.home, "draw": m.odds_spf.draw,
                            "away": m.odds_spf.away} if m.odds_spf and m.odds_spf.home else None,
                    "rspf": {"home": m.odds_rspf.home, "draw": m.odds_rspf.draw,
                             "away": m.odds_rspf.away, "goal": m.odds_rspf.goal_line}
                             if m.odds_rspf and m.odds_rspf.home else None,
                    "disc_spf_pct": m.odds_spf.discrepancy_pct if m.odds_spf else 0,
                    "disc_rspf_pct": m.odds_rspf.discrepancy_pct if m.odds_rspf else 0,
                    "trend_spf": m.trend_spf,
                    "trend_rspf": m.trend_rspf,
                    "data_sources": m.data_sources,
                    "full_score": m.full_score,
                }
                for m in self._matches
            ]
        }
        write_json_atomically(CACHE_UNIFIED, data, backup=False)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    print("=" * 70)
    print("  Unified Dual-API Integration — Full System Test (v5)")
    print("=" * 70)
    print()

    api = UnifiedAPI()

    print("▶ 1. Fetching unified matches from all sources...")
    matches = api.get_unified_matches()
    print(f"   ✅ {len(matches)} unified matches")
    print()

    print("▶ 2. Data source coverage:")
    source_counts = {}
    for m in matches:
        for s in m.data_sources:
            source_counts[s] = source_counts.get(s, 0) + 1
    for src, count in sorted(source_counts.items()):
        pct = count / len(matches) * 100 if matches else 0
        print(f"   {src}: {count}/{len(matches)} ({pct:.0f}%)")
    print()

    print("▶ 3. Market data completeness:")
    spf_count = sum(1 for m in matches if m.odds_spf and m.odds_spf.home)
    rspf_count = sum(1 for m in matches if m.odds_rspf and m.odds_rspf.home)
    crs_count = sum(1 for m in matches if m.odds_crs and m.odds_crs.score_map)
    ttg_count = sum(1 for m in matches if m.odds_ttg and m.odds_ttg.goals_map)
    hafu_count = sum(1 for m in matches if m.odds_hafu and m.odds_hafu.hafu_map)
    print(f"   SPF(1X2):  {spf_count}/{len(matches)}")
    print(f"   RSPF:      {rspf_count}/{len(matches)}")
    print(f"   CRS(比分): {crs_count}/{len(matches)}")
    print(f"   TTG(总球): {ttg_count}/{len(matches)}")
    print(f"   HAFU(半全):{hafu_count}/{len(matches)}")
    print()

    print("▶ 4. Cross-validation report:")
    report = api.cross_validate_all()
    v = report["validation"]
    print(f"   ✅ {v['ok']} matched  ⚠️ {v['discrepant']} discrepant  "
          f"❌ {v['missing_spf']} missing SPF  ❌ {v['missing_rspf']} missing RSPF")
    for d in report.get("details", [])[:5]:
        print(f"   {d['match']}: {'; '.join(d['issues'])}")
    print()

    print("▶ 5. Completed match results (with fallback):")
    results = api.fetch_results_with_fallback()
    if results:
        for r in results:
            print(f"   {r['match_name']}: {r.get('home_score','?')}-{r.get('away_score','?')}"
                  f" | {r.get('spf_result','?')} | src={r['source']}")
    else:
        print("   No completed results found.")
    print()

    print("▶ 6. Sample unified matches:")
    for m in matches[:4]:
        print(f"   {m.lottery_id} {m.display_name}")
        print(f"     IDs: JC={m.jingcai_match_id} ST={m.sporttery_match_id}")
        print(f"     State: {m.match_state} | Status: {m.match_status_name}")
        if m.odds_spf and m.odds_spf.home:
            d = m.odds_spf.discrepancy_pct
            flag = "⚠️" if d > 5 else "✅"
            print(f"     SPF: {m.odds_spf.home}/{m.odds_spf.draw}/{m.odds_spf.away} "
                  f"{flag} diff={d:.1f}% | 单关={m.single_spf}")
        if m.odds_rspf and m.odds_rspf.home:
            d = m.odds_rspf.discrepancy_pct
            flag = "⚠️" if d > 5 else "✅"
            print(f"     RSPF({m.odds_rspf.goal_line:+.0f}): "
                  f"{m.odds_rspf.home}/{m.odds_rspf.draw}/{m.odds_rspf.away} "
                  f"{flag} diff={d:.1f}%")
        print(f"     Sources: {'+'.join(m.data_sources)}")
        print()

    print("=" * 70)
    print(f"  ✅ Unified cache saved to {CACHE_UNIFIED}")
    print("=" * 70)
