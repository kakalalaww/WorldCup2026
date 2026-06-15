"""
Unified Dual-API Integration — 竞彩 + 体彩官方

Combines data from:
  1. 竞彩 API (justpost.haoyun999.cn)
     - GetSimpleMatchsAll:  SPF/RSPF odds + single-game flags (24 fields)
     - GetSinglePassMatchs: 66 fields — trends, English names, all single flags
     - GetMatchs:            matchId + state + English names (bridge)
     - GetMatchsResult:      completed match scores & SP results
     - GetTraditionaMatchs:  14-field lottery with infohubmatchid bridge + scores

  2. 体彩官方 API (webapi.sporttery.cn)
     - getMatchCalculatorV1: HAD/HHAD/CRS(31 scores)/TTG(0-7)/HAFU — all markets

Key bridges between APIs:
  - 竞彩 GetTraditionaMatchs.infohubmatchid → 体彩 getMatchCalculatorV1 matchId
  - 竞彩 GetSinglePassMatchs.homeEn/awayEn → 体彩 getMatchCalculatorV1 team names
  - 竞彩 lotteryId → 体彩 matchNumStr (both use 周一013 format)

Usage:
    from unified_api import UnifiedAPI
    api = UnifiedAPI()
    matches = api.get_unified_matches()          # All matches with all data
    api.cross_validate_all()                     # Full cross-validation
    results = api.fetch_results_with_fallback()  # Get settled results
"""

from __future__ import annotations

import json
import os
import urllib.request
import urllib.error
import time as time_module
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Set, Tuple

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# 竞彩 API
JC_BASE = "https://justpost.haoyun999.cn/api/Game"
JC_SIMPLE = f"{JC_BASE}/GetSimpleMatchsAll"
JC_SINGLE_PASS = f"{JC_BASE}/GetSinglePassMatchs"
JC_MATCHS = f"{JC_BASE}/GetMatchs"
JC_RESULTS = f"{JC_BASE}/GetMatchsResult"
JC_TRADITIONAL = f"{JC_BASE}/GetTraditionaMatchs"
JC_CHAMPIONS = f"{JC_BASE}/GetFootballChampionSPs"

# 体彩官方 API
ST_BASE = "https://webapi.sporttery.cn/gateway/uniform/football"
ST_CALCULATOR = f"{ST_BASE}/getMatchCalculatorV1.qry?channel=c"
ST_ODDS_HISTORY = f"{ST_BASE}/getOddsHistoryV1.qry"

# Cache paths
CACHE_JC_SIMPLE = "data/live/current_odds.json"
CACHE_JC_RESULTS = "data/live/match_results.json"
CACHE_ST_CALCULATOR = "data/live/sporttery_odds.json"
CACHE_UNIFIED = "data/live/unified_matches.json"

UA = "Mozilla/5.0"
UA_MOBILE = "Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X)"

# Market code mapping
JC_TO_ST_MARKET = {"1X2": "HAD", "RSPF": "HHAD", "CorrectScore": "CRS",
                    "TotalGoals": "TTG", "HalfFull": "HAFU"}
ST_TO_JC_MARKET = {v: k for k, v in JC_TO_ST_MARKET.items()}

# Chinese → English team name mapping (comprehensive)
CN_TO_EN = {
    "西班牙": "Spain", "佛得角": "CapeVerde", "比利时": "Belgium", "埃及": "Egypt",
    "沙特": "SaudiArabia", "乌拉圭": "Uruguay", "伊朗": "Iran", "新西兰": "NewZealand",
    "法国": "France", "塞内加尔": "Senegal", "伊拉克": "Iraq", "挪威": "Norway",
    "阿根廷": "Argentina", "阿尔及利": "Algeria", "奥地利": "Austria", "约旦": "Jordan",
    "葡萄牙": "Portugal", "刚果金": "DRCongo", "英格兰": "England", "克罗地亚": "Croatia",
    "加纳": "Ghana", "巴拿马": "Panama", "乌兹别克": "Uzbekistan", "哥伦比亚": "Colombia",
    "德国": "Germany", "库拉索": "Curacao", "荷兰": "Netherlands", "日本": "Japan",
    "科特迪瓦": "IvoryCoast", "厄瓜多尔": "Ecuador", "瑞典": "Sweden", "突尼斯": "Tunisia",
    "加拿大": "Canada", "波黑": "BosniaHerzegovina", "美国": "USA", "巴西": "Brazil",
    "澳大利亚": "Australia", "土耳其": "Turkiye", "墨西哥": "Mexico", "南非": "SouthAfrica",
    "韩国": "SouthKorea", "捷克": "Czechia", "摩洛哥": "Morocco", "瑞士": "Switzerland",
    "卡塔尔": "Qatar", "巴拉圭": "Paraguay", "海地": "Haiti", "苏格兰": "Scotland",
    # Short forms from traditional lottery
    "西班牙": "Spain", "佛得角": "CapeVerde", "塞内加": "Senegal", "挪  威": "Norway",
    "阿尔及": "Algeria", "克罗地": "Croatia", "哥伦比": "Colombia", "乌兹别": "Uzbekistan",
    "澳大利": "Australia", "巴拿马": "Panama", "刚果金": "DRCongo", "法  国": "France",
    "英格兰": "England", "加  纳": "Ghana", "南  非": "SouthAfrica", "捷  克": "Czechia",
    "波  黑": "BosniaHerzegovina", "土耳其": "Turkiye", "摩洛哥": "Morocco", "苏格兰": "Scotland",
    "墨西哥": "Mexico", "韩  国": "SouthKorea",
}
EN_TO_CN = {v: k for k, v in CN_TO_EN.items() if len(k) < 10}


def _translate_team(cn_name: str) -> str:
    """CN→EN translate + normalize. Single entry point for all team name resolution."""
    en = CN_TO_EN.get(cn_name, cn_name)
    return EN_NAME_NORMALIZE.get(en, en)


# Normalize English team names from different API sources.
# v4.2: Centralized normalization — all API responses pass through this
# before being used as match keys.  Space variants, FIFA-style names, and
# short/long aliases are all resolved to canonical CamelCase keys matching
# teams.json and EN_NAME_NORMALIZE in predictor.py.
EN_NAME_NORMALIZE = {
    # Space → CamelCase (API sources disagree on spacing)
    "Cape Verde": "CapeVerde",
    "Saudi Arabia": "SaudiArabia",
    "New Zealand": "NewZealand",
    "South Africa": "SouthAfrica",
    "South Korea": "SouthKorea",
    "Korea Republic": "SouthKorea",
    "North Korea": "NorthKorea",
    "Costa Rica": "CostaRica",
    "El Salvador": "ElSalvador",
    "Ivory Coast": "IvoryCoast",
    "Cote d'Ivoire": "IvoryCoast",
    "Bosnia Herzegovina": "BosniaHerzegovina",
    "Bosnia-Herzegovina": "BosniaHerzegovina",
    "Trinidad Tobago": "TrinidadTobago",
    "Trinidad and Tobago": "TrinidadTobago",
    "Solomon Islands": "SolomonIslands",
    # FIFA-style → canonical
    "USA": "USA",
    "United States": "USA",
    "DR Congo": "DRCongo",
    "Democratic Rep Congo": "DRCongo",
    "Congo DR": "DRCongo",
}
    "South Africa": "SouthAfrica",
    "South Korea": "SouthKorea",
    "Bosnia Herzegovina": "BosniaHerzegovina",
    "BosniaHerzegovina": "BosniaHerzegovina",
    "Ivory Coast": "IvoryCoast",
    "IvoryCoast": "IvoryCoast",
    "Costa Rica": "CostaRica",
    "Burkina Faso": "BurkinaFaso",
    "North Korea": "NorthKorea",
    "El Salvador": "ElSalvador",
    "Trinidad Tobago": "TrinidadTobago",
    "Solomon Islands": "SolomonIslands",
}


def normalize_team_name(name: str) -> str:
    """Normalize English team names to consistent CamelCase format."""
    if not name:
        return name
    # Direct lookup
    if name in EN_NAME_NORMALIZE:
        return EN_NAME_NORMALIZE[name]
    # Case-insensitive lookup
    name_lower = name.lower()
    for k, v in EN_NAME_NORMALIZE.items():
        if k.lower() == name_lower:
            return v
    # Remove spaces as fallback
    return name.replace(" ", "")


def make_match_key(home: str, away: str) -> str:
    """Create normalized match key: 'HomeEn vs AwayEn'."""
    return f"{normalize_team_name(home)} vs {normalize_team_name(away)}"


# ---------------------------------------------------------------------------
# Unified data model
# ---------------------------------------------------------------------------

@dataclass
class UnifiedOdds:
    """Odds for a single market from both sources."""
    market: str                    # "1X2" / "RSPF" / "CorrectScore" / etc.
    home: Optional[float] = None
    draw: Optional[float] = None
    away: Optional[float] = None
    goal_line: Optional[float] = None
    # Source-specific
    jingcai_source: Optional[str] = None     # which 竞彩 endpoint
    sporttery_source: Optional[str] = None    # which 体彩 endpoint
    jingcai_odds: Optional[Dict] = None
    sporttery_odds: Optional[Dict] = None
    # Cross-validation
    discrepancy_pct: float = 0.0
    # Correct score / TTG specific
    score_map: Optional[Dict[str, float]] = None  # "1-0": 5.65
    goals_map: Optional[Dict[int, float]] = None   # 0: 10.50, 1: 4.40
    hafu_map: Optional[Dict[str, float]] = None    # "HH": 2.20, etc.


@dataclass
class UnifiedMatch:
    """Complete match data from all API sources."""
    # Identity
    match_name: str                    # "Spain vs CapeVerde"
    home_en: str
    away_en: str
    home_cn: str
    away_cn: str

    # Bridge keys
    jingcai_match_id: int = 0          # 竞彩 matchId (290xxxx)
    sporttery_match_id: int = 0        # 体彩 matchId (204xxxx)
    lottery_id: str = ""               # "周一013"

    # Schedule
    match_time: str = ""
    match_date: str = ""
    cut_off_time: str = ""             # Betting deadline
    league: str = "世界杯"

    # Status
    match_state: int = 0               # 0=未开始, 1=上半场, 2=中场, 3=下半场, 4=加时, 5=点球, 10=完赛
    match_status_name: str = ""        # "Selling" / "End" / "Live"

    # Rankings
    home_rank: str = ""
    away_rank: str = ""

    # Single-game betting flags
    single_spf: bool = False
    single_rqspf: bool = False
    single_bf: bool = False            # Correct score
    single_jq: bool = False            # Total goals
    single_bqc: bool = False           # Half/full

    # Unified odds — all markets
    odds_spf: Optional[UnifiedOdds] = None
    odds_rspf: Optional[UnifiedOdds] = None
    odds_crs: Optional[UnifiedOdds] = None
    odds_ttg: Optional[UnifiedOdds] = None
    odds_hafu: Optional[UnifiedOdds] = None

    # Trends (竞彩 GetSinglePassMatchs)
    trend_spf: Dict[str, int] = field(default_factory=dict)   # {home/draw/away: -1/0/1}
    trend_rspf: Dict[str, int] = field(default_factory=dict)

    # Result (if completed)
    home_score: Optional[int] = None
    away_score: Optional[int] = None
    home_half_score: Optional[int] = None
    away_half_score: Optional[int] = None
    spf_result: Optional[str] = None      # "胜"/"平"/"负"
    rqspf_result: Optional[str] = None
    bf_result: Optional[str] = None       # "2:0"
    jq_result: Optional[str] = None       # total goals "2"
    bqc_result: Optional[str] = None      # "胜胜"

    # Metadata
    data_sources: List[str] = field(default_factory=list)
    last_updated: str = ""

    # Raw data for debugging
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
        """Human-readable match name with Chinese."""
        return f"{self.home_en}({self.home_cn}) vs {self.away_en}({self.away_cn})"

    def summary(self) -> str:
        """One-line summary."""
        parts = [f"{self.lottery_id} {self.match_name}"]
        if self.odds_spf and self.odds_spf.home:
            parts.append(f"SPF:{self.odds_spf.home}/{self.odds_spf.draw}/{self.odds_spf.away}")
        if self.odds_rspf and self.odds_rspf.goal_line:
            parts.append(f"RSPF({self.odds_rspf.goal_line:+.0f})")
        if self.full_score:
            parts.append(f"FT:{self.full_score}")
        flags = []
        if self.single_spf: flags.append("单关")
        if flags: parts.append(",".join(flags))
        parts.append(f"src:{'+'.join(self.data_sources)}")
        return " | ".join(parts)


# ---------------------------------------------------------------------------
# Unified API Client
# ---------------------------------------------------------------------------

class UnifiedAPI:
    """Unified client that integrates all API sources.

    Usage:
        api = UnifiedAPI()
        matches = api.get_unified_matches()        # Full unified data
        report = api.cross_validate_all()          # Validation report
        results = api.fetch_results_with_fallback() # Results (with fallback)
    """

    def __init__(self):
        self._cache: Dict[str, Any] = {}
        self._matches: List[UnifiedMatch] = []
        self._match_index: Dict[str, UnifiedMatch] = {}

    # ==================================================================
    # Public API
    # ==================================================================

    def get_unified_matches(self, refresh: bool = True) -> List[UnifiedMatch]:
        """Fetch and merge all data sources into unified match objects."""
        if not refresh and self._matches:
            return self._matches

        # Fetch all sources in parallel
        jc_simple_data = self._fetch_jc_simple()
        jc_single_data = self._fetch_jc_single_pass()
        jc_matchs_data = self._fetch_jc_matchs()
        jc_trad_data = self._fetch_jc_traditional()
        st_calc_data = self._fetch_st_calculator()

        # Build unified matches
        self._matches = self._merge_all(
            jc_simple_data, jc_single_data, jc_matchs_data,
            jc_trad_data, st_calc_data
        )

        # Index by match_name and lottery_id
        self._match_index = {}
        for m in self._matches:
            self._match_index[m.match_name] = m
            if m.lottery_id:
                self._match_index[m.lottery_id] = m

        # Cache
        self._save_unified_cache()

        return self._matches

    def get_match(self, home: str, away: str) -> Optional[UnifiedMatch]:
        """Find match by English team names."""
        key = f"{home} vs {away}"
        if key not in self._match_index:
            self.get_unified_matches(refresh=False)
        return self._match_index.get(key)

    def cross_validate_all(self) -> Dict:
        """Full cross-validation report across all data sources."""
        matches = self.get_unified_matches()
        report = {
            "total_matches": len(matches),
            "sources_available": [],
            "matches_per_source": {},
            "validation": {"ok": 0, "discrepant": 0, "missing_spf": 0, "missing_rspf": 0},
            "details": [],
        }

        # Source availability
        sources = set()
        for m in matches:
            for s in m.data_sources:
                sources.add(s)
                report["matches_per_source"][s] = report["matches_per_source"].get(s, 0) + 1
        report["sources_available"] = sorted(sources)

        # Per-match validation
        for m in matches:
            detail = {
                "match": m.match_name,
                "lottery_id": m.lottery_id,
                "sources": m.data_sources,
                "single_spf": m.single_spf,
                "issues": [],
            }

            # Check SPF cross-validation
            if m.odds_spf:
                jc = m.odds_spf.jingcai_odds or {}
                st = m.odds_spf.sporttery_odds or {}
                disc = m.odds_spf.discrepancy_pct
                if disc > 5.0:
                    detail["issues"].append(
                        f"SPF偏差{disc:.1f}%: JC={jc} vs ST={st}")
                    report["validation"]["discrepant"] += 1
                else:
                    report["validation"]["ok"] += 1
            elif "jingcai_simple" in m.data_sources:
                report["validation"]["missing_spf"] += 1
                detail["issues"].append("SPF missing (deep handicap)")

            # Check RSPF cross-validation
            if m.odds_rspf and m.odds_rspf.discrepancy_pct > 5.0:
                detail["issues"].append(
                    f"RSPF偏差{m.odds_rspf.discrepancy_pct:.1f}%")

            if detail["issues"]:
                report["details"].append(detail)

        return report

    def fetch_results_with_fallback(self) -> List[Dict]:
        """Fetch completed match results with multi-level fallback.

        Returns list of result dicts with keys:
          match_name, home_score, away_score, half_score, spf_result,
          rqspf_result, bf_result, jq_result, source
        """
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

        # Level 2: Check GetMatchs for completed matches (state-based)
        jc_matchs = self._fetch_jc_matchs()
        for raw in jc_matchs.get("data", []):
            if isinstance(raw, dict) and raw.get("footMatchState", 0) >= 10:
                # Match is finished — but GetMatchs doesn't have scores
                pass  # Scores aren't in GetMatchs, only state

        # Level 3: Check GetTraditionaMatchs for scores
        trad = self._fetch_jc_traditional()
        for lottery in trad.get("data", []):
            for m in lottery.get("matchlist", []):
                czscore = m.get("czscore", "")
                if czscore and czscore != "":
                    home_cn = m.get("masterteamname", "").strip()
                    away_cn = m.get("guestteamname", "").strip()
                    home_en = _translate_team(home_cn)
                    away_en = _translate_team(away_cn)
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
        """竞彩 GetSimpleMatchsAll."""
        return self._http_get(JC_SIMPLE, UA, CACHE_JC_SIMPLE)

    def _fetch_jc_single_pass(self) -> Dict:
        """竞彩 GetSinglePassMatchs — 66 fields."""
        return self._http_get(JC_SINGLE_PASS, UA)

    def _fetch_jc_matchs(self) -> Dict:
        """竞彩 GetMatchs — match info + state."""
        return self._http_get(JC_MATCHS, UA)

    def _fetch_jc_results_raw(self) -> List[Dict]:
        """竞彩 GetMatchsResult."""
        raw = self._http_get(JC_RESULTS, UA)
        return raw.get("data", [])

    def _fetch_jc_traditional(self) -> Dict:
        """竞彩 GetTraditionaMatchs — 14场 + bridge IDs."""
        return self._http_get(JC_TRADITIONAL, UA)

    def _fetch_st_calculator(self) -> Dict:
        """体彩 getMatchCalculatorV1."""
        return self._http_get(ST_CALCULATOR, UA_MOBILE, CACHE_ST_CALCULATOR,
                              referer="https://m.sporttery.cn/mjc/jsq/zqspf/")

    # ==================================================================
    # Data merging
    # ==================================================================

    def _merge_all(self, jc_simple: Dict, jc_single: Dict, jc_matchs: Dict,
                   jc_trad: Dict, st_calc: Dict) -> List[UnifiedMatch]:
        """Merge all data sources into unified match objects."""
        merged = {}

        # --- Pass 1: 竞彩 GetSimpleMatchsAll (SPF/RSPF odds + single flags) ---
        for group in jc_simple.get("data", []):
            for raw in group.get("list", []):
                home_cn = raw.get("homeChs", "")
                away_cn = raw.get("awayChs", "")
                home_en = _translate_team(home_cn)
                away_en = _translate_team(away_cn)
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

                # Single flags
                m.single_spf = raw.get("singleSpfFoot", False)
                m.single_rqspf = raw.get("singleRqspfFoot", False)

                # SPF odds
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

                # RSPF odds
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

        # --- Pass 2: 竞彩 GetSinglePassMatchs (trends, English names, all flags) ---
        for group in jc_single.get("data", []):
            for raw in group.get("list", []):
                home_en = raw.get("homeEn", "")
                away_en = raw.get("awayEn", "")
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

                # All single flags
                m.single_spf = m.single_spf or raw.get("singleSpfFoot", False)
                m.single_rqspf = m.single_rqspf or raw.get("singleRqspfFoot", False)
                m.single_bf = raw.get("singleBfFoot", False)
                m.single_jq = raw.get("singleJqFoot", False)
                m.single_bqc = raw.get("singleBqcFoot", False)

                # Trends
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

        # --- Pass 3: 竞彩 GetMatchs (state info) ---
        for raw in jc_matchs.get("data", []):
            if not isinstance(raw, dict):
                continue
            home_en = raw.get("homeEn", "")
            away_en = raw.get("awayEn", "")
            if not home_en or not away_en:
                continue
            key = make_match_key(home_en, away_en)
            if key in merged:
                merged[key].match_state = raw.get("footMatchState", 0)
                merged[key].jingcai_match_id = raw.get("matchId", merged[key].jingcai_match_id)
                if "jingcai_matchs" not in merged[key].data_sources:
                    merged[key].data_sources.append("jingcai_matchs")
            else:
                # New match not in simple/single pass (completed matches)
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

        # --- Pass 4: 体彩 getMatchCalculatorV1 (full market odds) ---
        val = st_calc.get("value", {})
        for day_block in val.get("matchInfoList", []):
            for raw in day_block.get("subMatchList", []):
                home_cn = raw.get("homeTeamAbbName", "")
                away_cn = raw.get("awayTeamAbbName", "")
                home_en = _translate_team(home_cn)
                away_en = _translate_team(away_cn)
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

                # Merge/enrich SPF (HAD)
                had = raw.get("had", {})
                if had.get("h"):
                    st_spf = {
                        "home": float(had["h"]),
                        "draw": float(had["d"]),
                        "away": float(had["a"]),
                    }
                    if m.odds_spf:
                        m.odds_spf.sporttery_source = "getMatchCalculatorV1"
                        m.odds_spf.sporttery_odds = st_spf
                        # Calculate discrepancy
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

                # Merge/enrich RSPF (HHAD)
                hhad = raw.get("hhad", {})
                if hhad.get("h"):
                    st_rspf = {
                        "home": float(hhad["h"]),
                        "draw": float(hhad["d"]),
                        "away": float(hhad["a"]),
                        "goal": float(hhad.get("goalLine", "0")),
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

                # CRS (correct score)
                crs = raw.get("crs", {})
                score_map = {}
                for k, v in crs.items():
                    if k.startswith("s") and not k.endswith("f") and len(k) == 6:
                        try:
                            hg = int(k[1:3])
                            ag = int(k[4:6])
                            score_map[f"{hg}-{ag}"] = float(v)
                        except (ValueError, TypeError):
                            pass
                if score_map:
                    m.odds_crs = UnifiedOdds(
                        market="CorrectScore", score_map=score_map,
                        sporttery_source="getMatchCalculatorV1")

                # TTG (total goals)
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
                    m.odds_ttg = UnifiedOdds(
                        market="TotalGoals", goals_map=goals_map,
                        sporttery_source="getMatchCalculatorV1")

                # HAFU (half/full)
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
                    m.odds_hafu = UnifiedOdds(
                        market="HalfFull", hafu_map=hafu_map,
                        sporttery_source="getMatchCalculatorV1")

                merged[key] = m

        # --- Pass 5: 竞彩 GetTraditionaMatchs (bridge ID + scores) ---
        for lottery in jc_trad.get("data", []):
            for raw in lottery.get("matchlist", []):
                # Try to match by infohubmatchid to sporttery
                sporttery_id = raw.get("infohubmatchid", "0")
                home_cn = raw.get("masterteamname", "").strip()
                away_cn = raw.get("guestteamname", "").strip()
                home_en = _translate_team(home_cn)
                away_en = _translate_team(away_cn)
                key = make_match_key(home_en, away_en)

                if key in merged:
                    m = merged[key]
                    if m.sporttery_match_id == 0 and sporttery_id != "0":
                        m.sporttery_match_id = int(sporttery_id)

                # Check for completed scores
                czscore = raw.get("czscore", "")
                if czscore and ":" in czscore and key in merged:
                    parts = czscore.split(":")
                    merged[key].home_score = int(parts[0])
                    merged[key].away_score = int(parts[1])
                    merged[key].spf_result = raw.get("result")
                    merged[key].data_sources.append("jingcai_traditional")

        # --- Post-process: set date from match_time ---
        for m in merged.values():
            if m.match_time and not m.match_date:
                m.match_date = m.match_time[:10]

        return sorted(merged.values(), key=lambda m: m.match_time or "z")

    # ==================================================================
    # Utilities
    # ==================================================================

    # Cache TTLs in seconds
    CACHE_TTL_ODDS = 300       # 5 minutes for live odds
    CACHE_TTL_RESULTS = 600    # 10 minutes for settled results
    CACHE_TTL_STATIC = 3600    # 1 hour for schedule/teams

    @staticmethod
    def _http_get(url: str, user_agent: str, cache_path: str = "",
                  referer: str = "", timeout: int = 15,
                  max_retries: int = 3, cache_ttl: int = 0,
                  force_refresh: bool = False) -> Dict:
        """HTTP GET with retry, backoff, caching with TTL, and error handling.

        Args:
            max_retries: Number of retry attempts (3 = 1 primary + 2 retries).
            cache_ttl: Cache validity in seconds. 0 = use default based on URL type.
            force_refresh: If True, skip cache and force a fresh fetch.
        """
        # --- Cache check with TTL ---
        if cache_path and os.path.exists(cache_path) and not force_refresh:
            try:
                mtime = os.path.getmtime(cache_path)
                age = time_module.time() - mtime
                # Infer TTL from URL if not explicitly set
                ttl = cache_ttl
                if ttl == 0:
                    if "Result" in url or "result" in url.lower():
                        ttl = UnifiedAPI.CACHE_TTL_RESULTS
                    elif "GetSimple" in url or "SinglePass" in url:
                        ttl = UnifiedAPI.CACHE_TTL_ODDS
                    else:
                        ttl = UnifiedAPI.CACHE_TTL_STATIC
                if age < ttl:
                    try:
                        with open(cache_path, "r", encoding="utf-8-sig") as f:
                            data = json.load(f)
                        # Don't return cached errors
                        if isinstance(data, dict) and data.get("code") != -1:
                            return data
                    except Exception:
                        pass
            except Exception:
                pass

        # --- HTTP request with retry + exponential backoff ---
        headers = {"User-Agent": user_agent}
        if referer:
            headers["Referer"] = referer

        last_error = ""
        for attempt in range(max_retries):
            try:
                req = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    body = resp.read().decode("utf-8-sig")
                data = json.loads(body)

                # Validate response structure
                if isinstance(data, dict) and data.get("code") not in (None, -1):
                    code = data.get("code")
                    if code != 0 and code != 200:
                        last_error = f"API error code {code}: {data.get('info', data.get('message', 'unknown'))}"
                        if attempt < max_retries - 1:
                            time_module.sleep(2 ** attempt)
                            continue

                # Save cache on success
                if cache_path and isinstance(data, dict) and data.get("code", -1) != -1:
                    os.makedirs(os.path.dirname(cache_path), exist_ok=True)
                    tmp = cache_path + ".tmp"
                    with open(tmp, "w", encoding="utf-8") as f:
                        json.dump(data, f, indent=2, ensure_ascii=False)
                    try:
                        os.replace(tmp, cache_path)
                    except OSError:
                        pass

                return data

            except urllib.error.HTTPError as e:
                last_error = f"HTTP {e.code}: {e.reason}"
                if attempt < max_retries - 1:
                    time_module.sleep(2 ** attempt)
            except urllib.error.URLError as e:
                last_error = f"URL error: {e.reason}"
                if attempt < max_retries - 1:
                    time_module.sleep(2 ** attempt)
            except json.JSONDecodeError as e:
                last_error = f"JSON parse error: {e}"
                if attempt < max_retries - 1:
                    time_module.sleep(2 ** attempt)
            except Exception as e:
                last_error = str(e)
                if attempt < max_retries - 1:
                    time_module.sleep(2 ** attempt)

        # --- All retries exhausted: try stale cache as last resort ---
        if cache_path and os.path.exists(cache_path):
            try:
                with open(cache_path, "r", encoding="utf-8-sig") as f:
                    stale = json.load(f)
                if isinstance(stale, dict) and stale.get("code") != -1:
                    return stale
            except Exception:
                pass

        return {"code": -1, "data": [], "error": last_error}

    def _resolve_match_name(self, home_cn: str, away_cn: str) -> str:
        """Resolve English match name from Chinese team names."""
        home_en = _translate_team(home_cn)
        away_en = _translate_team(away_cn)
        return make_match_key(home_en, away_en)

    def _save_unified_cache(self) -> None:
        """Save unified matches to JSON cache."""
        data = {
            "updated_at": datetime.now().isoformat(),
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
        os.makedirs(os.path.dirname(CACHE_UNIFIED), exist_ok=True)
        with open(CACHE_UNIFIED, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)


# ---------------------------------------------------------------------------
# CLI & Test
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    print("=" * 70)
    print("  Unified Dual-API Integration — Full System Test")
    print("=" * 70)
    print()

    api = UnifiedAPI()

    # 1. Fetch unified matches
    print("▶ 1. Fetching unified matches from all sources...")
    matches = api.get_unified_matches()
    print(f"   ✅ {len(matches)} unified matches")
    print()

    # 2. Source coverage
    print("▶ 2. Data source coverage:")
    source_counts = {}
    for m in matches:
        for s in m.data_sources:
            source_counts[s] = source_counts.get(s, 0) + 1
    for src, count in sorted(source_counts.items()):
        pct = count / len(matches) * 100 if matches else 0
        print(f"   {src}: {count}/{len(matches)} ({pct:.0f}%)")
    print()

    # 3. Market coverage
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

    # 4. Cross-validation
    print("▶ 4. Cross-validation report:")
    report = api.cross_validate_all()
    v = report["validation"]
    print(f"   ✅ {v['ok']} matched  ⚠️ {v['discrepant']} discrepant  "
          f"❌ {v['missing_spf']} missing SPF  ❌ {v['missing_rspf']} missing RSPF")
    for d in report.get("details", [])[:5]:
        print(f"   {d['match']}: {'; '.join(d['issues'])}")
    print()

    # 5. Results
    print("▶ 5. Completed match results (with fallback):")
    results = api.fetch_results_with_fallback()
    if results:
        for r in results:
            print(f"   {r['match_name']}: {r.get('home_score','?')}-{r.get('away_score','?')}"
                  f" | {r.get('spf_result','?')} | src={r['source']}")
    else:
        print("   No completed results found across all sources.")
    print()

    # 6. Detailed match display
    print("▶ 6. Sample unified matches:")
    for m in matches[:4]:
        print(f"   {m.lottery_id} {m.display_name}")
        print(f"     IDs: JC={m.jingcai_match_id} ST={m.sporttery_match_id}")
        print(f"     State: {m.match_state} | Status: {m.match_status_name}")
        print(f"     Time: {m.match_time}")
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
        if m.trend_rspf:
            print(f"     RSPF趋势: {m.trend_rspf}")
        if m.odds_crs and m.odds_crs.score_map:
            top = sorted(m.odds_crs.score_map.items(), key=lambda x: x[1])[:3]
            print(f"     CRS top-3: {', '.join(f'{s}@{o}' for s,o in top)}")
        print(f"     Sources: {'+'.join(m.data_sources)}")
        print()

    print("=" * 70)
    print(f"  ✅ Unified cache saved to {CACHE_UNIFIED}")
    print("=" * 70)
