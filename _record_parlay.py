"""受控录入串关注单到 bankroll.json。

用途：
- 将已出票但未经过主 CLI 下单入口的串关票，按结构化 legs 安全补录到账本
- 强制通过 `Bankroll.record_historical_import()`，避免脚本直接改写 JSON 破坏完整性

示例：
  python _record_parlay.py --preset netherlands-ivorycoast-t2
  python _record_parlay.py --preset netherlands-ivorycoast-t3 --dry-run
"""

from __future__ import annotations

import argparse
import json
import os
from typing import Any, Dict

import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "src"))

from bankroll import Bankroll  # noqa: E402


PRESETS: Dict[str, Dict[str, Any]] = {
    "netherlands-ivorycoast-t2": {
        "date": "2026-06-14",
        "match": "Netherlands T2 x IvoryCoast +1",
        "bet_type": "parlay_2x1",
        "market": "parlay",
        "odds": round(3.15 * 1.47, 2),
        "stake": 25.0,
        "model_prob": 0.117,
        "confidence": "low",
        "notes": "总进球2球(3.15) × 科特迪瓦+1胜(1.47)",
        "legs": [
            {"match": "Netherlands vs Japan", "bet_type": "total_goals_2", "odds": 3.15},
            {"match": "IvoryCoast vs Ecuador", "bet_type": "rspf_home", "goal": 1.0, "odds": 1.47},
        ],
        "decision_snapshot": {
            "score": 0.20,
            "grade": "D",
            "action": "reject",
            "market_regime": "volatile",
            "stake_multiplier": 0.0,
            "reject_reason": "negative edge entertainment bet",
            "notes": [
                "entertainment parlay: both legs have negative calibrated edge",
                "total goals market overround ~20-30%",
                "RSPF odds too short vs model fair",
            ],
            "calibrated_prob": round(0.117 * 0.72, 4),
            "calibration_reliability": 0.72,
            "odds_used": round(3.15 * 1.47, 2),
        },
    },
    "netherlands-ivorycoast-t3": {
        "date": "2026-06-14",
        "match": "Netherlands T3 x IvoryCoast +1",
        "bet_type": "parlay_2x1",
        "market": "parlay",
        "odds": round(3.30 * 1.47, 2),
        "stake": 25.0,
        "model_prob": 0.112,
        "confidence": "low",
        "notes": "总进球3球(3.30) × 科特迪瓦+1胜(1.47)",
        "legs": [
            {"match": "Netherlands vs Japan", "bet_type": "total_goals_3", "odds": 3.30},
            {"match": "IvoryCoast vs Ecuador", "bet_type": "rspf_home", "goal": 1.0, "odds": 1.47},
        ],
        "decision_snapshot": {
            "score": 0.20,
            "grade": "D",
            "action": "reject",
            "market_regime": "volatile",
            "stake_multiplier": 0.0,
            "reject_reason": "negative edge entertainment bet",
            "notes": [
                "entertainment parlay: both legs have negative calibrated edge",
                "total goals market overround ~20-30%",
                "RSPF odds too short vs model fair",
            ],
            "calibrated_prob": round(0.112 * 0.72, 4),
            "calibration_reliability": 0.72,
            "odds_used": round(3.30 * 1.47, 2),
        },
    },
}


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="安全补录串关注单到账本")
    parser.add_argument("--preset", choices=sorted(PRESETS), required=True, help="选择预设票模板")
    parser.add_argument(
        "--bankroll",
        default=os.path.join("data", "bankroll.json"),
        help="账本路径，默认 data/bankroll.json",
    )
    parser.add_argument(
        "--reason",
        default="historical parlay import via controlled script",
        help="外部补录原因，会写入注单 notes",
    )
    parser.add_argument("--dry-run", action="store_true", help="仅展示将要写入的结构，不落盘")
    return parser


def main() -> None:
    args = _build_parser().parse_args()
    payload = dict(PRESETS[args.preset])
    bankroll = Bankroll(save_path=args.bankroll)

    if args.dry_run:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return

    bet = bankroll.record_historical_import(
        date=payload["date"],
        match=payload["match"],
        bet_type=payload["bet_type"],
        odds=float(payload["odds"]),
        model_prob=float(payload["model_prob"]),
        stake=float(payload["stake"]),
        confidence=str(payload["confidence"]),
        market=str(payload["market"]),
        notes=str(payload["notes"]),
        legs=payload["legs"],
        decision_snapshot=payload["decision_snapshot"],
        reason=args.reason,
        strategy_version="v5",
        import_batch_id=f"preset:{args.preset}",
    )
    print(
        f"已录入: {bet.bet_id} | {bet.match} | @{bet.odds:.2f} × ¥{bet.stake:.0f} | "
        f"manual_settlement_required={bet.manual_settlement_required}"
    )


if __name__ == "__main__":
    main()
