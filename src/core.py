"""
Shared core primitives for the WorldCup2026 workspace.

Responsibilities:
  - team-name canonicalization / registry
  - shared HTTP client with retry + TTL cache
  - atomic JSON helpers
  - version / endpoint / cache constants
"""

from __future__ import annotations

import json
import os
import re
import time as time_module
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Optional


STRATEGY_VERSION = "v5.2"


class UnknownTeamError(ValueError):
    """Raised when a team cannot be resolved to a known canonical team."""


CN_TO_EN: Dict[str, str] = {
    "西班牙": "Spain",
    "佛得角": "Cape Verde",
    "比利时": "Belgium",
    "埃及": "Egypt",
    "沙特": "Saudi Arabia",
    "乌拉圭": "Uruguay",
    "伊朗": "Iran",
    "新西兰": "New Zealand",
    "法国": "France",
    "塞内加尔": "Senegal",
    "伊拉克": "Iraq",
    "挪威": "Norway",
    "阿根廷": "Argentina",
    "阿尔及利亚": "Algeria",
    "阿尔及利": "Algeria",
    "奥地利": "Austria",
    "约旦": "Jordan",
    "葡萄牙": "Portugal",
    "刚果金": "DR Congo",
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
    "科特迪瓦": "Ivory Coast",
    "厄瓜多尔": "Ecuador",
    "瑞典": "Sweden",
    "突尼斯": "Tunisia",
    "加拿大": "Canada",
    "波黑": "Bosnia Herzegovina",
    "美国": "USA",
    "巴西": "Brazil",
    "澳大利亚": "Australia",
    "土耳其": "Turkiye",
    "墨西哥": "Mexico",
    "南非": "South Africa",
    "韩国": "South Korea",
    "捷克": "Czechia",
    "摩洛哥": "Morocco",
    "瑞士": "Switzerland",
    "卡塔尔": "Qatar",
    "巴拉圭": "Paraguay",
    "海地": "Haiti",
    "苏格兰": "Scotland",
    # truncated variants from 体彩/传统足彩 payloads
    "塞内加": "Senegal",
    "挪  威": "Norway",
    "克罗地": "Croatia",
    "哥伦比": "Colombia",
    "乌兹别": "Uzbekistan",
    "澳大利": "Australia",
    "法  国": "France",
    "加  纳": "Ghana",
    "南  非": "South Africa",
    "捷  克": "Czechia",
    "波  黑": "Bosnia Herzegovina",
    "韩  国": "South Korea",
}

EN_NAME_NORMALIZE: Dict[str, str] = {
    "Cape Verde": "CapeVerde",
    "Saudi Arabia": "SaudiArabia",
    "New Zealand": "NewZealand",
    "South Africa": "SouthAfrica",
    "South Korea": "SouthKorea",
    "Korea Republic": "SouthKorea",
    "Ivory Coast": "IvoryCoast",
    "Cote d'Ivoire": "IvoryCoast",
    "Bosnia Herzegovina": "BosniaHerzegovina",
    "Bosnia-Herzegovina": "BosniaHerzegovina",
    "United States": "USA",
    "United States of America": "USA",
    "DR Congo": "DRCongo",
    "Congo DR": "DRCongo",
    "Democratic Rep Congo": "DRCongo",
}


def _workspace_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _resolve_path(path: str | os.PathLike[str]) -> Path:
    p = Path(path)
    if p.is_absolute():
        return p
    return _workspace_root() / p


def _safe_alnum_key(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", value.lower())


def _camelize_unknown(value: str) -> str:
    parts = re.split(r"[^A-Za-z0-9]+", value)
    parts = [p for p in parts if p]
    if not parts:
        return value.strip()
    return "".join(part[:1].upper() + part[1:] for part in parts)


@dataclass
class TeamRecord:
    team_id: str
    storage_key: str
    display_name: str
    info: Dict[str, Any]
    aliases: set[str] = field(default_factory=set)


class TeamRegistry:
    """Canonical team identity registry backed by data/teams.json."""

    def __init__(self, teams_path: str = "data/teams.json"):
        self.teams_path = _resolve_path(teams_path)
        self.records: Dict[str, TeamRecord] = {}
        self.alias_index: Dict[str, str] = {}
        self.storage_index: Dict[str, str] = {}
        self._load()

    def _load(self) -> None:
        payload = read_json_file(self.teams_path, default={})
        teams = payload.get("teams", payload)
        if not isinstance(teams, dict):
            raise ValueError(f"Invalid teams payload in {self.teams_path}")

        inverse_cn: Dict[str, list[str]] = {}
        for cn, en in CN_TO_EN.items():
            inverse_cn.setdefault(normalize_alias_key(en), []).append(cn)

        reverse_en_aliases: Dict[str, list[str]] = {}
        for alias, canonical in EN_NAME_NORMALIZE.items():
            reverse_en_aliases.setdefault(canonical, []).append(alias)

        for storage_key, info in teams.items():
            canonical = EN_NAME_NORMALIZE.get(storage_key, storage_key)
            team_id = canonical.replace(" ", "")
            display_name = storage_key
            aliases = {
                storage_key,
                canonical,
                display_name,
                team_id,
                team_id.replace("_", ""),
            }
            aliases.update(reverse_en_aliases.get(team_id, []))
            aliases.update(info.get("aliases", []) if isinstance(info, dict) else [])
            aliases.update(info.get("cn_aliases", []) if isinstance(info, dict) else [])
            aliases.update(info.get("api_aliases", []) if isinstance(info, dict) else [])
            aliases.update(inverse_cn.get(normalize_alias_key(storage_key), []))
            aliases.update(inverse_cn.get(normalize_alias_key(team_id), []))

            record = TeamRecord(
                team_id=team_id,
                storage_key=storage_key,
                display_name=display_name,
                info=dict(info),
                aliases={a for a in aliases if a},
            )
            self.records[team_id] = record
            self.storage_index[storage_key] = team_id
            for alias in record.aliases:
                self.alias_index[normalize_alias_key(alias)] = team_id

    def resolve(self, raw_name: str, *, strict: bool = False) -> str:
        if not raw_name:
            if strict:
                raise UnknownTeamError("Empty team name")
            return raw_name
        direct = CN_TO_EN.get(raw_name, raw_name)
        direct = EN_NAME_NORMALIZE.get(direct, direct)
        candidates = [
            raw_name,
            direct,
            raw_name.strip(),
            direct.strip(),
            raw_name.replace(" ", ""),
            direct.replace(" ", ""),
        ]
        for candidate in candidates:
            key = normalize_alias_key(candidate)
            if key in self.alias_index:
                return self.alias_index[key]
        if strict:
            raise UnknownTeamError(f"Unknown team: {raw_name}")
        return direct if direct in self.records else _camelize_unknown(direct)

    def get_record(self, raw_name: str, *, strict: bool = False) -> Optional[TeamRecord]:
        try:
            team_id = self.resolve(raw_name, strict=strict)
        except UnknownTeamError:
            return None
        return self.records.get(team_id)

    def get_info(self, raw_name: str, *, strict: bool = False) -> Optional[Dict[str, Any]]:
        record = self.get_record(raw_name, strict=strict)
        return dict(record.info) if record else None

    def get_storage_key(self, raw_name: str, *, strict: bool = False) -> Optional[str]:
        record = self.get_record(raw_name, strict=strict)
        return record.storage_key if record else None

    def known_team_ids(self) -> set[str]:
        return set(self.records.keys())


_DEFAULT_TEAM_REGISTRY: Optional[TeamRegistry] = None


def get_team_registry(teams_path: str = "data/teams.json") -> TeamRegistry:
    global _DEFAULT_TEAM_REGISTRY
    resolved = _resolve_path(teams_path)
    if _DEFAULT_TEAM_REGISTRY is None or _DEFAULT_TEAM_REGISTRY.teams_path != resolved:
        _DEFAULT_TEAM_REGISTRY = TeamRegistry(str(resolved))
    return _DEFAULT_TEAM_REGISTRY


def normalize_alias_key(name: str) -> str:
    if not name:
        return ""
    translated = CN_TO_EN.get(name, name)
    normalized = EN_NAME_NORMALIZE.get(translated, translated)
    return _safe_alnum_key(normalized)


def translate_team(cn_or_en_name: str, *, strict: bool = False) -> str:
    return get_team_registry().resolve(cn_or_en_name, strict=strict)


def normalize_team_name(name: str, *, strict: bool = False) -> str:
    return get_team_registry().resolve(name, strict=strict)


def get_team_info(name: str, *, strict: bool = False) -> Optional[Dict[str, Any]]:
    return get_team_registry().get_info(name, strict=strict)


def make_match_key(home: str, away: str, *, strict: bool = False) -> str:
    return f"{normalize_team_name(home, strict=strict)} vs {normalize_team_name(away, strict=strict)}"


def read_json_file(path: str | os.PathLike[str], default: Any = None) -> Any:
    resolved = _resolve_path(path)
    if not resolved.exists():
        return default
    with resolved.open("r", encoding="utf-8-sig") as handle:
        return json.load(handle)


def write_json_atomically(path: str | os.PathLike[str], data: Any, *, backup: bool = False) -> None:
    resolved = _resolve_path(path)
    resolved.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = resolved.with_suffix(resolved.suffix + ".tmp")
    bak_path = resolved.with_suffix(resolved.suffix + ".bak")
    with tmp_path.open("w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2, ensure_ascii=False)
    if backup and resolved.exists():
        try:
            os.replace(resolved, bak_path)
        except OSError:
            pass
    os.replace(tmp_path, resolved)


TTL_ODDS = 300
TTL_RESULTS = 600
TTL_STATIC = 3600

UA_DESKTOP = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
UA_MOBILE = "Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X)"


def http_get(
    url: str,
    *,
    user_agent: str = UA_DESKTOP,
    cache_path: str = "",
    referer: str = "",
    timeout: int = 15,
    max_retries: int = 3,
    cache_ttl: int = 0,
    force_refresh: bool = False,
) -> Dict[str, Any]:
    if cache_ttl == 0:
        url_lower = url.lower()
        if "result" in url_lower:
            cache_ttl = TTL_RESULTS
        elif "getsimple" in url_lower or "singlepass" in url_lower or "calculator" in url_lower:
            cache_ttl = TTL_ODDS
        else:
            cache_ttl = TTL_STATIC

    resolved_cache = str(_resolve_path(cache_path)) if cache_path else ""
    if resolved_cache and os.path.exists(resolved_cache) and not force_refresh:
        try:
            age = time_module.time() - os.path.getmtime(resolved_cache)
            if age < cache_ttl:
                cached = read_json_file(resolved_cache, default=None)
                if isinstance(cached, dict) and cached.get("code") not in (-1,):
                    return cached
        except Exception:
            pass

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
            if isinstance(data, dict):
                code = data.get("code")
                if code is not None and code not in (0, 200):
                    last_error = (
                        f"API error code {code}: "
                        f"{data.get('info', data.get('message', 'unknown'))}"
                    )
                    if attempt < max_retries - 1:
                        time_module.sleep(2**attempt)
                        continue
            if resolved_cache and isinstance(data, dict) and data.get("code", -1) != -1:
                write_json_atomically(resolved_cache, data)
            return data
        except urllib.error.HTTPError as exc:
            last_error = f"HTTP {exc.code}: {exc.reason}"
        except urllib.error.URLError as exc:
            last_error = f"URL error: {exc.reason}"
        except json.JSONDecodeError as exc:
            last_error = f"JSON parse error: {exc}"
        except Exception as exc:
            last_error = str(exc)
        if attempt < max_retries - 1:
            time_module.sleep(2**attempt)

    if resolved_cache and os.path.exists(resolved_cache):
        stale = read_json_file(resolved_cache, default=None)
        if isinstance(stale, dict) and stale.get("code") not in (-1,):
            return stale
    return {"code": -1, "data": [], "error": last_error}


JC_BASE = "https://justpost.haoyun999.cn/api/Game"
JC_SIMPLE = f"{JC_BASE}/GetSimpleMatchsAll"
JC_SINGLE_PASS = f"{JC_BASE}/GetSinglePassMatchs"
JC_MATCHS = f"{JC_BASE}/GetMatchs"
JC_RESULTS = f"{JC_BASE}/GetMatchsResult"
JC_TRADITIONAL = f"{JC_BASE}/GetTraditionaMatchs"

ST_BASE = "https://webapi.sporttery.cn/gateway/uniform/football"
ST_CALCULATOR = f"{ST_BASE}/getMatchCalculatorV1.qry?channel=c"

CACHE_JC_SIMPLE = "data/live/current_odds.json"
CACHE_JC_RESULTS = "data/live/match_results.json"
CACHE_ST_CALCULATOR = "data/live/sporttery_odds.json"
CACHE_UNIFIED = "data/live/unified_matches.json"
