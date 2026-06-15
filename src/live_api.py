"""
Live Sporttery odds adapter for the World Cup betting system.

The project still keeps data/matches.json as an offline fallback, but live
analysis should use this module so recommendations respect current odds,
single-pass flags, and RSPF/SPF availability.
"""

from __future__ import annotations

import json
import os
import urllib.request
import urllib.error
import time as time_module
from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, Iterable, List, Optional

from odds_history import OddsTracker


def _http_get_with_retry(url: str, timeout: int = 15, max_retries: int = 3,
                          cache_path: str = "", cache_ttl: int = 300) -> Dict:
    """Robust HTTP GET with retry, exponential backoff, and optional cache."""
    import os as _os
    # Cache hit with TTL
    if cache_path and _os.path.exists(cache_path):
        try:
            mtime = _os.path.getmtime(cache_path)
            if time_module.time() - mtime < cache_ttl:
                with open(cache_path, "r", encoding="utf-8-sig") as f:
                    data = json.load(f)
                if isinstance(data, dict) and data.get("code") not in (-1,):
                    return data
        except Exception:
            pass

    last_error = ""
    for attempt in range(max_retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read().decode("utf-8-sig")
            data = json.loads(body)
            if cache_path:
                _os.makedirs(_os.path.dirname(cache_path), exist_ok=True)
                tmp = cache_path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(data, f, indent=2, ensure_ascii=False)
                try:
                    _os.replace(tmp, cache_path)
                except OSError:
                    pass
            return data
        except urllib.error.HTTPError as e:
            last_error = f"HTTP {e.code}"
        except urllib.error.URLError as e:
            last_error = f"URL: {e.reason}"
        except json.JSONDecodeError as e:
            last_error = f"JSON: {e}"
        except Exception as e:
            last_error = str(e)
        if attempt < max_retries - 1:
            time_module.sleep(2 ** attempt)

    # Stale cache fallback
    if cache_path and _os.path.exists(cache_path):
        try:
            with open(cache_path, "r", encoding="utf-8-sig") as f:
                return json.load(f)
        except Exception:
            pass
    return {"code": -1, "data": [], "error": last_error}


API_URL = "https://justpost.haoyun999.cn/api/Game/GetSimpleMatchsAll"
RESULTS_API_URL = "https://justpost.haoyun999.cn/api/Game/GetMatchsResult"
WORLD_CUP_LEAGUE_KEYWORDS = ("世界杯", "world cup", "fifa world cup")


CN_TO_EN = {
    "加拿大": "Canada",
    "波黑": "BosniaHerzegovina",
    "美国": "USA",
    "巴拉圭": "Paraguay",
    "卡塔尔": "Qatar",
    "瑞士": "Switzerland",
    "巴西": "Brazil",
    "摩洛哥": "Morocco",
    "海地": "Haiti",
    "苏格兰": "Scotland",
    "澳大利亚": "Australia",
    "土耳其": "Turkiye",
    "德国": "Germany",
    "库拉索": "Curacao",
    "荷兰": "Netherlands",
    "日本": "Japan",
    "科特迪瓦": "IvoryCoast",
    "厄瓜多尔": "Ecuador",
    "瑞典": "Sweden",
    "突尼斯": "Tunisia",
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
    "墨西哥": "Mexico",
    "南非": "South Africa",
    "韩国": "South Korea",
    "捷克": "Czechia",
}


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
        """Convert to analyzer-compatible match dict."""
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


# ---------------------------------------------------------------------------
# Match Result types & fetching (GetMatchsResult)
# ---------------------------------------------------------------------------

@dataclass
class LiveResult:
    """A completed match result from the 竞彩 API."""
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
    spf_result: str          # "胜" / "平" / "负"
    spf_sp: float
    rqspf_result: str
    rqspf_sp: float
    bf_result: str           # e.g. "2:0"
    bf_sp: float
    jq_result: str           # total goals e.g. "2"
    jq_sp: float
    bqc_result: str          # half/full e.g. "胜胜"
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


def fetch_live_results(url: str = RESULTS_API_URL, timeout: int = 15,
                       cache_path: str = "data/live/match_results.json") -> List[LiveResult]:
    """Fetch completed match results from the 竞彩 API and cache the raw JSON."""
    payload = _http_get_with_retry(url, timeout=timeout, cache_path=cache_path, cache_ttl=600)
    if payload.get("code") == -1:
        raise RuntimeError(f"Results API unreachable: {payload.get('error', 'unknown')}")
    return parse_live_results(payload)


def load_live_results(path: str = "data/live/match_results.json") -> List[LiveResult]:
    """Load cached match results from disk."""
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8-sig") as f:
        payload = json.load(f)
    return parse_live_results(payload)


def parse_live_results(payload: Dict) -> List[LiveResult]:
    """Parse GetMatchsResult API response into LiveResult objects."""
    if payload.get("code") not in (0, "0", None):
        raise ValueError(f"Results API returned non-success code: {payload.get('code')}")

    results: List[LiveResult] = []
    for raw in payload.get("data", []):
        if not raw.get("matchFinishedUpdateDate"):
            continue  # skip unfinished matches

        home_chs = raw.get("hometeamchs", "")
        away_chs = raw.get("awayteamchs", "")
        home = CN_TO_EN.get(home_chs, home_chs)
        away = CN_TO_EN.get(away_chs, away_chs)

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


def map_results_to_bets(results: List[LiveResult],
                         bets: List[Dict]) -> Dict[str, LiveResult]:
    """Match API results to bankroll bets by (home, away) key.

    Returns dict keyed by 'Home vs Away'.
    """
    mapping: Dict[str, LiveResult] = {}
    for r in results:
        mapping[r.match_name] = r
    return mapping


def _parse_date(match_time: str, fallback: str = "") -> str:
    # Prefer the API sale/lottery date.  It is the date users see in the
    # 竞彩 UI (周五003 etc.) and matches bankroll order dates.  matchTime can
    # fall after midnight and is kept separately for kickoff context.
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


def fetch_live_payload(url: str = API_URL, timeout: int = 15,
                       cache_path: str = "data/live/current_odds.json") -> Dict:
    """Fetch live API JSON with retry + cache TTL (5 min for live odds)."""
    return _http_get_with_retry(url, timeout=timeout, cache_path=cache_path, cache_ttl=300)


def load_live_payload(path: str = "data/live/current_odds.json") -> Dict:
    if not os.path.exists(path) and os.path.exists("live_odds_latest.json"):
        path = "live_odds_latest.json"
    with open(path, "r", encoding="utf-8-sig") as f:
        return json.load(f)


def parse_live_payload(payload: Dict) -> List[LiveMatch]:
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


def _load_known_teams(teams_path: str = "data/teams.json") -> set[str]:
    try:
        with open(teams_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        teams = data.get("teams", data)
        if isinstance(teams, dict):
            return set(teams.keys())
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        pass
    return set()


def filter_world_cup_matches(matches: List[LiveMatch],
                             teams_path: str = "data/teams.json") -> List[LiveMatch]:
    """
    Keep only trusted World Cup fixtures.

    Rules:
      - league must look like World Cup
      - home/away must both resolve to known teams in teams.json
    """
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
                     cache_path: str = "data/live/current_odds.json",
                     *,
                     world_cup_only: bool = True,
                     teams_path: str = "data/teams.json",
                     record_history: bool = True) -> List[LiveMatch]:
    if refresh:
        payload = fetch_live_payload(cache_path=cache_path)
    else:
        payload = load_live_payload(cache_path)
    matches = parse_live_payload(payload)
    if world_cup_only:
        matches = filter_world_cup_matches(matches, teams_path=teams_path)

    # Record odds history for line movement tracking
    if record_history:
        _record_odds_history(matches)

    return matches


def _record_odds_history(matches: List[LiveMatch]):
    """Record current odds snapshot for line movement tracking."""
    try:
        tracker = OddsTracker()
        recorded = tracker.record_batch(matches)
        if recorded > 0:
            pass  # Silent success — avoids noise in CLI output
    except Exception as e:
        # Never let odds recording crash the main flow
        print(f"⚠️  Odds history recording skipped: {e}")


def live_matches_to_analyzer_matches(matches: List[LiveMatch],
                                     include_non_single: bool = False,
                                     include_spf: bool = True,
                                     include_rspf: bool = True) -> List[Dict]:
    """Return analyzer-compatible matches with available SPF/RSPF markets."""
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
