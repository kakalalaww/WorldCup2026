"""
Sporttery.cn (中国体育彩票官方) calculator API adapter.

Cross-validates and supplements the 竞彩 API (justpost.haoyun999.cn) with:
  - Richer odds: HAD(SPF) / HHAD(RSPF) / CRS(31 correct scores) / TTG(0-7 goals) / HAFU
  - Official support rates & pool status
  - Odds history tracking
  - Match results via web scraping fallback (when 竞彩 GetMatchsResult is empty)

Usage:
    from sporttery_api import SportteryAPI
    api = SportteryAPI()
    matches = api.fetch_calculator_matches()  # Live odds for all markets
    api.cross_validate(haoyun_matches)        # Compare vs 竞彩 odds
"""

from __future__ import annotations

import json
import os
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

CALCULATOR_API = (
    "https://webapi.sporttery.cn/gateway/uniform/football/"
    "getMatchCalculatorV1.qry?channel=c"
)
ODDS_HISTORY_API = (
    "https://webapi.sporttery.cn/gateway/uniform/football/"
    "getOddsHistoryV1.qry"
)
CACHE_PATH = "data/live/sporttery_odds.json"
USER_AGENT = "Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X)"
REFERER = "https://m.sporttery.cn/mjc/jsq/zqspf/"

# Pool code mapping: sporttery → our internal market names
POOL_MAP = {
    "HAD": "1X2",       # 胜平负
    "HHAD": "RSPF",     # 让球胜平负
    "CRS": "CorrectScore",  # 正确比分
    "TTG": "TotalGoals",    # 总进球
    "HAFU": "HalfFull",     # 半全场
}

# sporttery.cn → English name mapping (supplements CN_TO_EN in live_api.py)
SPORTTERY_CN_TO_EN = {
    "西班牙": "Spain",
    "佛得角": "CapeVerde",
    "比利时": "Belgium",
    "埃及": "Egypt",
    "沙特": "SaudiArabia",
    "乌拉圭": "Uruguay",
    "伊朗": "Iran",
    "新西兰": "NewZealand",
    "法国": "France",
    "塞内加尔": "Senegal",
    "伊拉克": "Iraq",
    "挪威": "Norway",
    "阿根廷": "Argentina",
    "阿尔及利": "Algeria",
    "奥地利": "Austria",
    "约旦": "Jordan",
    "葡萄牙": "Portugal",
    "刚果金": "DRCongo",
    "英格兰": "England",
    "克罗地亚": "Croatia",
    "加纳": "Ghana",
    "巴拿马": "Panama",
    "乌兹别克": "Uzbekistan",
    "哥伦比亚": "Colombia",
    "德国": "Germany",
    "库拉索": "Curacao",
    "荷兰": "Netherlands",
    "日本": "Japan",
    "科特迪瓦": "IvoryCoast",
    "厄瓜多尔": "Ecuador",
    "瑞典": "Sweden",
    "突尼斯": "Tunisia",
    "加拿大": "Canada",
    "波黑": "BosniaHerzegovina",
    "美国": "USA",
    "巴西": "Brazil",
    "澳大利亚": "Australia",
    "土耳其": "Turkiye",
    "墨西哥": "Mexico",
    "南非": "SouthAfrica",
    "韩国": "SouthKorea",
    "捷克": "Czechia",
    "摩洛哥": "Morocco",
    "瑞士": "Switzerland",
    "卡塔尔": "Qatar",
    "巴拉圭": "Paraguay",
    "海地": "Haiti",
    "苏格兰": "Scotland",
    "俄罗斯": "Russia",  # not participating but keep mapping
}


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------

@dataclass
class SportteryMatch:
    """A single match from the sporttery.cn calculator API."""
    match_id: int
    match_num_str: str       # e.g. "周一013"
    match_date: str          # e.g. "2026-06-16"
    match_time: str          # e.g. "00:00:00"
    home_abb: str            # Chinese abbrev
    away_abb: str
    home_en: str             # English name
    away_en: str
    league: str
    match_status: str        # "Selling" / "End" etc.
    home_rank: str
    away_rank: str

    # Single/bet flags
    betting_single: int      # 1 = single-game betting available
    betting_all_up: int

    # Market odds (direct from API, strings to preserve precision)
    had: Dict[str, str] = field(default_factory=dict)     # HAD: h/d/a odds
    hhad: Dict[str, str] = field(default_factory=dict)    # HHAD: h/d/a + goalLine
    crs: Dict[str, str] = field(default_factory=dict)     # CRS: sXXsYY odds
    ttg: Dict[str, str] = field(default_factory=dict)     # TTG: s0-s7 odds
    hafu: Dict[str, str] = field(default_factory=dict)    # HAFU: hh/hd/ha etc.

    # Pool status
    pool_list: List[Dict] = field(default_factory=list)
    odds_list: List[Dict] = field(default_factory=list)

    raw: Dict = field(default_factory=dict)

    @property
    def match_name(self) -> str:
        return f"{self.home_en} vs {self.away_en}"

    @property
    def date(self) -> str:
        return self.match_date

    @property
    def spf_odds(self) -> Optional[Dict[str, float]]:
        """HAD market as {home, draw, away} float odds."""
        if not self.had.get("h"):
            return None
        return {
            "home": float(self.had["h"]),
            "draw": float(self.had["d"]),
            "away": float(self.had["a"]),
        }

    @property
    def rspf_odds(self) -> Optional[Dict[str, float]]:
        """HHAD market as {home, draw, away, goal} float odds."""
        if not self.hhad.get("h"):
            return None
        return {
            "home": float(self.hhad["h"]),
            "draw": float(self.hhad["d"]),
            "away": float(self.hhad["a"]),
            "goal": float(self.hhad.get("goalLine", "0")),
        }

    @property
    def goal_line(self) -> float:
        """Handicap goal line from HHAD."""
        return float(self.hhad.get("goalLine", "0"))

    @property
    def single_spf(self) -> bool:
        """Check if SPF market supports single-game betting."""
        for p in self.pool_list:
            if p.get("poolCode") == "HAD":
                return p.get("bettingSingle", 0) == 1
        return False

    def get_correct_score_odds(self) -> Dict[str, float]:
        """Parse CRS odds: 's01s02' → {odds}."""
        scores = {}
        for key, val in self.crs.items():
            if key.startswith("s") and not key.endswith("f") and len(key) == 6:
                home_goals = int(key[1:3])
                away_goals = int(key[4:6])
                scores[f"{home_goals}-{away_goals}"] = float(val)
        return scores

    def get_ttg_odds(self) -> Dict[int, float]:
        """Parse TTG odds: 's0'-'s7' → {goals: odds}."""
        goals = {}
        for i in range(8):
            key = f"s{i}"
            if key in self.ttg:
                try:
                    goals[i] = float(self.ttg[key])
                except (ValueError, TypeError):
                    pass
        return goals

    def to_analyzer_dict(self) -> Dict:
        """Convert to format compatible with analyzer.py."""
        return {
            "date": self.match_date,
            "time": self.match_time,
            "home": self.home_en,
            "away": self.away_en,
            "league": self.league,
            "lottery_id": self.match_num_str,
            "source": "sporttery",
            "status": self.match_status,
            "goal": self.goal_line,
            "odds": self.spf_odds,
            "rspf": self.rspf_odds,
            "correct_score_odds": self.get_correct_score_odds(),
            "ttg_odds": self.get_ttg_odds(),
            "single_spf": self.single_spf,
        }


@dataclass
class SportteryResponse:
    """Parsed response from the sporttery calculator API."""
    matches: List[SportteryMatch]
    total_count: int
    last_update: str
    leagues: List[Dict]
    raw: Dict = field(default_factory=dict)

    def find_match(self, home_en: str, away_en: str) -> Optional[SportteryMatch]:
        """Find by English team names."""
        for m in self.matches:
            if m.home_en == home_en and m.away_en == away_en:
                return m
        return None

    def find_by_lottery_id(self, lottery_id: str) -> Optional[SportteryMatch]:
        """Find by lottery ID like '周一013'."""
        for m in self.matches:
            if m.match_num_str == lottery_id:
                return m
        return None


# ---------------------------------------------------------------------------
# API Client
# ---------------------------------------------------------------------------

class SportteryAPI:
    """Client for the sporttery.cn official calculator API."""

    def __init__(self, cache_path: str = CACHE_PATH):
        self.cache_path = cache_path
        self._cache: Optional[SportteryResponse] = None

    # ------------------------------------------------------------------
    # Fetching
    # ------------------------------------------------------------------

    def fetch_calculator_matches(
        self, use_cache: bool = False
    ) -> SportteryResponse:
        """Fetch live match odds from sporttery.cn calculator API.

        Returns all matches with full market odds: HAD, HHAD, CRS(31 scores),
        TTG(0-7 goals), HAFU.
        """
        if use_cache and self._cache is not None:
            return self._cache

        raw = self._api_get(CALCULATOR_API)
        response = self._parse_calculator_response(raw)

        # Cache to disk
        self._save_cache(raw)

        self._cache = response
        return response

    def fetch_odds_history(
        self, match_id: int, pool_code: str = "HAD"
    ) -> Optional[Dict]:
        """Fetch odds history for a specific match and pool.

        Note: This endpoint may require specific timing/parameters.
        """
        url = (
            f"{ODDS_HISTORY_API}?matchId={match_id}&poolCode={pool_code}"
        )
        try:
            raw = self._api_get(url)
            return raw
        except Exception:
            return None

    # ------------------------------------------------------------------
    # Cross-validation
    # ------------------------------------------------------------------

    def cross_validate(
        self,
        haoyun_matches: List[Dict],
        tolerance: float = 0.05,
    ) -> List[Dict]:
        """Cross-validate 竞彩 API odds against sporttery.cn official odds.

        Args:
            haoyun_matches: List of match dicts from live_api.py
            tolerance: Max relative difference before flagging (default 5%)

        Returns:
            List of validation results with discrepancies flagged.
        """
        sporttery = self.fetch_calculator_matches()
        results = []

        for hm in haoyun_matches:
            home = hm.get("home", "")
            away = hm.get("away", "")
            sm = sporttery.find_match(home, away)

            if sm is None:
                results.append({
                    "match": f"{home} vs {away}",
                    "status": "missing",
                    "note": "Not found in sporttery.cn (may have started/finished)",
                })
                continue

            discrepancies = []
            # Compare SPF odds
            spf_jc = hm.get("odds", {})
            spf_st = sm.spf_odds
            if spf_jc and spf_st:
                for side in ["home", "draw", "away"]:
                    jc_odd = spf_jc.get(side)
                    st_odd = spf_st.get(side)
                    if jc_odd and st_odd:
                        diff = abs(jc_odd - st_odd) / st_odd
                        if diff > tolerance:
                            discrepancies.append({
                                "market": "SPF",
                                "side": side,
                                "jingcai": jc_odd,
                                "sporttery": st_odd,
                                "diff_pct": round(diff * 100, 2),
                            })

            # Compare RSPF odds
            rspf_jc = hm.get("rspf", {})
            rspf_st = sm.rspf_odds
            if rspf_jc and rspf_st:
                for side in ["home", "draw", "away"]:
                    jc_odd = rspf_jc.get(side)
                    st_odd = rspf_st.get(side)
                    if jc_odd and st_odd:
                        diff = abs(jc_odd - st_odd) / st_odd
                        if diff > tolerance:
                            discrepancies.append({
                                "market": "RSPF",
                                "side": side,
                                "jingcai": jc_odd,
                                "sporttery": st_odd,
                                "diff_pct": round(diff * 100, 2),
                            })

            results.append({
                "match": f"{home} vs {away}",
                "status": "validated",
                "jingcai_match_id": hm.get("lottery_id", ""),
                "sporttery_match_id": sm.match_num_str,
                "single_spf_jc": hm.get("single_spf", False),
                "single_spf_st": sm.single_spf,
                "discrepancies": discrepancies,
                "ok": len(discrepancies) == 0,
            })

        return results

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _api_get(self, url: str, timeout: int = 15) -> Dict:
        """Make a GET request to the sporttery API."""
        req = urllib.request.Request(url, headers={
            "User-Agent": USER_AGENT,
            "Referer": REFERER,
        })
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8-sig")
        return json.loads(body)

    def _parse_calculator_response(self, raw: Dict) -> SportteryResponse:
        """Parse the getMatchCalculatorV1 response."""
        value = raw.get("value", {})
        match_info_list = value.get("matchInfoList", [])
        league_list = value.get("leagueList", [])
        total_count = value.get("totalCount", 0)
        last_update = value.get("lastUpdateTime", "")

        matches = []
        for day_block in match_info_list:
            for raw_m in day_block.get("subMatchList", []):
                home_en = SPORTTERY_CN_TO_EN.get(
                    raw_m.get("homeTeamAbbName", ""), raw_m.get("homeTeamAbbName", "")
                )
                away_en = SPORTTERY_CN_TO_EN.get(
                    raw_m.get("awayTeamAbbName", ""), raw_m.get("awayTeamAbbName", "")
                )

                m = SportteryMatch(
                    match_id=raw_m.get("matchId", 0),
                    match_num_str=raw_m.get("matchNumStr", ""),
                    match_date=raw_m.get("matchDate", ""),
                    match_time=raw_m.get("matchTime", ""),
                    home_abb=raw_m.get("homeTeamAbbName", ""),
                    away_abb=raw_m.get("awayTeamAbbName", ""),
                    home_en=home_en,
                    away_en=away_en,
                    league=raw_m.get("leagueAbbName", ""),
                    match_status=raw_m.get("matchStatus", ""),
                    home_rank=raw_m.get("homeRank", ""),
                    away_rank=raw_m.get("awayRank", ""),
                    betting_single=raw_m.get("bettingSingle", 0),
                    betting_all_up=raw_m.get("bettingAllUp", 0),
                    had=raw_m.get("had", {}),
                    hhad=raw_m.get("hhad", {}),
                    crs=raw_m.get("crs", {}),
                    ttg=raw_m.get("ttg", {}),
                    hafu=raw_m.get("hafu", {}),
                    pool_list=raw_m.get("poolList", []),
                    odds_list=raw_m.get("oddsList", []),
                    raw=raw_m,
                )
                matches.append(m)

        return SportteryResponse(
            matches=matches,
            total_count=total_count,
            last_update=last_update,
            leagues=league_list,
            raw=raw,
        )

    def _save_cache(self, raw: Dict) -> None:
        """Save raw API response to disk."""
        os.makedirs(os.path.dirname(self.cache_path), exist_ok=True)
        with open(self.cache_path, "w", encoding="utf-8") as f:
            json.dump(raw, f, indent=2, ensure_ascii=False)

    def load_cache(self) -> Optional[SportteryResponse]:
        """Load cached response from disk."""
        if not os.path.exists(self.cache_path):
            return None
        with open(self.cache_path, "r", encoding="utf-8-sig") as f:
            raw = json.load(f)
        return self._parse_calculator_response(raw)


# ---------------------------------------------------------------------------
# Quick CLI test
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    api = SportteryAPI()
    print("Fetching sporttery.cn calculator odds...")
    resp = api.fetch_calculator_matches()
    print(f"✅ {resp.total_count} matches | Updated: {resp.last_update}")
    print(f"   Leagues: {[l['leagueName'] for l in resp.leagues]}")
    print()

    for m in resp.matches[:4]:
        single = "🔵单关" if m.single_spf else "⚪过关"
        print(f"  {m.match_num_str} {m.home_abb}({m.home_en}) vs "
              f"{m.away_abb}({m.away_en})")
        spf = m.spf_odds
        rspf = m.rspf_odds
        if spf:
            print(f"    SPF: {spf['home']}/{spf['draw']}/{spf['away']}  {single}")
        if rspf:
            print(f"    RSPF({rspf['goal']:+.0f}): {rspf['home']}/{rspf['draw']}/{rspf['away']}")
        # Show a few correct score odds
        cs = m.get_correct_score_odds()
        top_cs = sorted(cs.items(), key=lambda x: x[1])[:5]
        if top_cs:
            print(f"    CRS top-5: {', '.join(f'{s}@{o}' for s,o in top_cs)}")
        print()

    # Cross-validate with 竞彩 if cache exists
    jc_cache = "data/live/current_odds.json"
    if os.path.exists(jc_cache):
        print("=" * 50)
        print("Cross-validation vs 竞彩 API:")
        try:
            from live_api import parse_live_payload
            with open(jc_cache, "r", encoding="utf-8-sig") as f:
                jc_raw = json.load(f)
            jc_matches = parse_live_payload(jc_raw)
            results = api.cross_validate([m.to_match_dict() for m in jc_matches])
            ok = sum(1 for r in results if r["ok"])
            missing = sum(1 for r in results if r["status"] == "missing")
            flagged = sum(1 for r in results if not r["ok"] and r["status"] != "missing")
            print(f"  ✅ {ok} matched  ⚠️ {flagged} discrepant  ❌ {missing} missing")
            for r in results:
                if not r["ok"]:
                    print(f"  {r['match']}: {r.get('status','')}")
                    for d in r.get("discrepancies", []):
                        print(f"    {d['market']}/{d['side']}: JC={d['jingcai']} vs ST={d['sporttery']} ({d['diff_pct']:.1f}%)")
        except Exception as e:
            print(f"  Cross-validation error: {e}")
