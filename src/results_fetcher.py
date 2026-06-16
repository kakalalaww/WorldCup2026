"""Compatibility wrapper over the unified result_store service."""

from __future__ import annotations

from typing import List

try:
    from src.live_api import LiveResult
    from src.result_store import (
        CACHE_PATH,
        add_manual_result,
        fetch_live_results_with_fallback,
        save_manual_cache,
        fetch_result_records_with_fallback,
    )
except ImportError:
    from live_api import LiveResult
    from result_store import (
        CACHE_PATH,
        add_manual_result,
        fetch_live_results_with_fallback,
        save_manual_cache,
        fetch_result_records_with_fallback,
    )


def load_cached_results(path: str = CACHE_PATH) -> List[LiveResult]:
    return [record.to_live_result() for record in fetch_result_records_with_fallback(path)
            if record.source in ("manual_cache", "known_results")]


def save_cached_results(results: List[LiveResult], path: str = CACHE_PATH):
    records = []
    for result in results:
        source = (result.raw or {}).get("source", "manual_cache")
        if source != "manual_cache":
            continue
        records.append(
            add_manual_result(
                result.home,
                result.away,
                result.home_score,
                result.away_score,
                result.date or result.finished_at,
                result.goal,
                path,
            )
        )
    if records:
        save_manual_cache(records, path)


def fetch_results_with_fallback(
    cache_path: str = CACHE_PATH,
) -> List[LiveResult]:
    return fetch_live_results_with_fallback(cache_path)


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
