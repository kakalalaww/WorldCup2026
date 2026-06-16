"""
World Cup 2026 Betting Analysis System v5.2
============================================
2026世界杯 中国体育彩票 竞彩足球分析系统 (v5统一重构版)

Features:
  - Poisson model with Dixon-Coles low-scoring adjustment
  - ELO-based expected goals → full match probability distribution
  - Multi-market: 1X2, Over/Under, BTTS, Asian Handicap
  - Shin's method for vig removal (handles favorite-longshot bias)
  - Adaptive Kelly criterion with drawdown protection
  - Monte Carlo tournament simulation (10,000+ iterations)
  - Historical backtesting framework
  - Rich terminal UI with color-coded output
  - HTML/Markdown report export

Usage:
  python main.py                         # Today's picks
  python main.py --date 2026-06-15       # Specific date
  python main.py --all                   # All scheduled matches
  python main.py --stats                 # Bankroll statistics
  python main.py --settle                # Settle pending bets
  python main.py --simulate              # Tournament simulation
  python main.py --simulate -n 50000     # 50k simulations
  python main.py --backtest              # Backtest on synthetic data
  python main.py --export report.html    # Export to HTML
"""

import argparse
import json
import os
import sys
from datetime import date, datetime

# Ensure src is in path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), 'src'))

from predictor import PoissonPredictor
from bankroll import Bankroll
from analyzer import ValueDetector, PickGenerator
from ui import TerminalUI
from live_api import get_live_matches, live_matches_to_analyzer_matches, map_results_to_bets
from order_review import review_pending_orders
from risk_profiles import (
    apply_generator_profile,
    apply_risk_profile,
    describe_profile,
    profile_choices,
)
from workspace_config import workspace_default_capital
from context import MatchContextEnricher


# ---------------------------------------------------------------------------
# UI singleton
# ---------------------------------------------------------------------------

ui = TerminalUI()


def _default_capital() -> float:
    return workspace_default_capital(os.path.dirname(__file__), fallback=1000.0)


def _ensure_utf8_stdio() -> None:
    """Avoid import-time stdio mutation; only wrap real console streams."""
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        buffer = getattr(stream, "buffer", None)
        if stream is None or buffer is None:
            continue
        encoding = getattr(stream, "encoding", "") or ""
        if encoding.lower().replace("-", "") == "utf8":
            continue
        try:
            import io

            setattr(
                sys,
                stream_name,
                io.TextIOWrapper(buffer, encoding='utf-8', errors='replace'),
            )
        except Exception:
            continue


# ---------------------------------------------------------------------------
# Component assembly
# ---------------------------------------------------------------------------

def build_components(args):
    """Initialize core components and apply the workspace risk profile."""
    predictor = PoissonPredictor()
    predictor.strict_team_lookup = True
    bankroll = Bankroll(initial_capital=args.capital)
    detector = ValueDetector(predictor, bankroll, vig_method='shin')
    applied_profile = apply_risk_profile(
        bankroll,
        detector,
        requested_name=getattr(args, 'risk_profile', None),
    )
    generator = PickGenerator(detector, bankroll)
    apply_generator_profile(generator, applied_profile.profile)
    context_enricher = MatchContextEnricher(predictor)
    predictor.set_context_enricher(context_enricher)
    predictor.use_context = getattr(args, 'use_context', False)  # controls depth
    return predictor, bankroll, detector, generator, applied_profile


# ---------------------------------------------------------------------------
# Command implementations
# ---------------------------------------------------------------------------

def cmd_today(args, bankroll: Bankroll, generator: PickGenerator):
    """Show today's picks with rich formatting."""
    today = date.today().isoformat()
    target_date = args.date or today

    ui.header(f"Match Analysis — {target_date}",
              f"Bankroll: ¥{bankroll.current_capital:,.0f} | "
              f"Profile: {getattr(bankroll, 'risk_profile', 'unconfigured')}")

    if args.live:
        generator.detector.predictor.clear_identity_quarantine()
        live = get_live_matches(refresh=not args.offline, predictor=generator.detector.predictor)
        matches = live_matches_to_analyzer_matches(
            live,
            include_non_single=args.include_non_single,
            include_rspf=args.include_rspf,
        )
        result = generator.daily_picks_from_matches(target_date, matches)
        ui.info(f"Live odds mode: {len(live)} API matches loaded; "
                f"{len(matches)} analyzer rows.")
        if generator.detector.predictor.identity_quarantine:
            ui.warning(f"Identity quarantine: skipped {len(generator.detector.predictor.identity_quarantine)} unresolved rows")
    else:
        result = generator.daily_picks(target_date)

    # Value bets
    ui.value_bets(result['picks'])

    # Pass matches
    if result.get('pass_matches'):
        ui.section(f"Passed Matches ({len(result['pass_matches'])})")
        for m in result['pass_matches']:
            pred = m['model']
            ou = m.get('over_25_prob', 0)
            goals = m.get('expected_goals', (0, 0))
            print(f"  {m['match']:<28} "
                  f"W/D/L: {pred['home']:.0%}/{pred['draw']:.0%}/{pred['away']:.0%}  "
                  f"xG: {goals[0]:.2f}-{goals[1]:.2f}  O2.5: {ou:.0%}")

    # Summary line
    total_stake = result.get('total_stake', 0)
    bankroll_remaining = result.get('remaining_bankroll', bankroll.current_capital)
    print(f"\n💡 Total exposure: ¥{total_stake:.0f} | "
          f"Remaining: ¥{bankroll_remaining:.0f} | "
          f"Daily limit: ¥{result.get('daily_limit', 0):.0f}")

    # Detailed analysis
    if result['picks'] and not args.brief:
        ui.section("Detailed Analysis")
        for pick in result['picks']:
            conf_emoji = {'high': '🟢', 'medium': '🟡', 'low': '🟠'}[pick.confidence]
            print(f"\n  {conf_emoji} {pick.match} → {pick.bet_type.upper()} @ {pick.odds:.2f}")
            print(f"     Stake: ¥{pick.recommended_stake:.0f} | Edge: {pick.edge:+.1%} | "
                  f"Confidence: {pick.confidence}")
            for line in pick.analysis.split('\n'):
                print(f"     {line}")


def cmd_all(args, bankroll: Bankroll, detector: ValueDetector):
    """Analyze all scheduled matches across all dates."""
    ui.header("All Scheduled Matches — Value Scan",
              f"Bankroll: ¥{bankroll.current_capital:,.0f} | "
              f"Profile: {getattr(bankroll, 'risk_profile', 'unconfigured')}")

    if args.live:
        detector.predictor.clear_identity_quarantine()
        live = get_live_matches(refresh=not args.offline, predictor=detector.predictor)
        matches = live_matches_to_analyzer_matches(
            live,
            include_non_single=args.include_non_single,
            include_rspf=args.include_rspf,
        )
        value_bets = detector.analyze_matches(matches)
        ui.info(f"Live odds mode: {len(live)} API matches loaded; "
                f"{len(matches)} analyzer rows.")
        if detector.predictor.identity_quarantine:
            ui.warning(f"Identity quarantine: skipped {len(detector.predictor.identity_quarantine)} unresolved rows")
    else:
        value_bets = detector.analyze_all_matches()

    if not value_bets:
        ui.info("No value bets found across any scheduled match.")
        ui.info("Discipline preserves capital — this is a good sign.")
        return

    print(f"\nFound {len(value_bets)} value opportunities across all dates:\n")

    # By date grouping
    from collections import defaultdict
    by_date = defaultdict(list)
    for vb in value_bets:
        by_date[vb.date].append(vb)

    for d in sorted(by_date):
        bets = by_date[d]
        total_stake = sum(b.recommended_stake for b in bets)
        print(f"\n{'='*65}")
        print(f"  📅 {d} — {len(bets)} picks, ¥{total_stake:.0f} total")
        print(f"{'='*65}")

        for vb in bets:
            conf_emoji = {'high': '🟢', 'medium': '🟡', 'low': '🟠'}[vb.confidence]
            bet_label = {
                'home': vb.match.split(' vs ')[0],
                'draw': 'Draw',
                'away': vb.match.split(' vs ')[1],
                'rspf_home': vb.match.split(' vs ')[0] + ' 让胜',
                'rspf_draw': '让平',
                'rspf_away': vb.match.split(' vs ')[1] + ' 让胜',
            }.get(vb.bet_type, vb.bet_type)

            market_tag = f' [{vb.market}]' if vb.market != '1X2' else ''
            print(f"  {conf_emoji} {vb.match:<28} → {bet_label:<15}{market_tag} "
                  f"@{vb.odds:>6.2f}  Edge:{vb.edge:>+7.1%}  "
                  f"¥{vb.recommended_stake:>7.0f}")

    # Grand total
    grand_total = sum(b.recommended_stake for b in value_bets)
    print(f"\n{'='*65}")
    print(f"  💰 Grand total stake needed: ¥{grand_total:,.0f} "
          f"({grand_total/bankroll.current_capital:.0%} of bankroll)")
    print(f"{'='*65}")


def cmd_stats(args, bankroll: Bankroll):
    """Show detailed bankroll statistics."""
    stats = bankroll.stats()

    ui.header("Bankroll Statistics")
    ui.bankroll_dashboard(stats)

    # Detailed stats
    print(f"\n  {'Initial Capital:':<22} ¥{stats.initial_capital:>12,.0f}")
    print(f"  {'Current Capital:':<22} ¥{stats.current_capital:>12,.0f}")
    print(f"  {'Risk Profile:':<22} {getattr(bankroll, 'risk_profile', 'unconfigured'):>12}")
    print(f"  {'Peak Capital:':<22} ¥{stats.peak_capital:>12,.0f}")
    print(f"  {'Total Profit:':<22} ¥{stats.total_profit:>+12,.0f}")
    print(f"  {'ROI (on turnover):':<22} {stats.roi:>+12.1%}")
    print(f"  {'Win Rate:':<22} {stats.win_rate:>11.0%} ({stats.wins}W/{stats.losses}L)")
    if stats.pushes:
        print(f"  {'Pushes:':<22} {stats.pushes:>12}")
    if stats.half_wins:
        print(f"  {'Half Wins:':<22} {stats.half_wins:>12}")
    print(f"  {'Total Staked:':<22} ¥{stats.total_staked:>12,.0f}")
    print(f"  {'Pending Bets:':<22} {stats.pending:>12}")
    print(f"  {'Pending Exposure:':<22} ¥{stats.pending_stake:>12,.0f}")
    print(f"  {'Today Capacity Left:':<22} ¥{stats.available_for_daily:>12,.0f}")

    # Risk metrics
    print(f"\n  {'Max Drawdown:':<22} {stats.max_drawdown:>11.1%}")
    print(f"  {'Current Drawdown:':<22} {stats.current_drawdown:>11.1%}")
    print(f"  {'Sharpe Ratio:':<22} {stats.sharpe_ratio:>12.3f}")
    print(f"  {'Profit Factor:':<22} {stats.profit_factor:>12.2f}")
    print(f"  {'Average Edge:':<22} {stats.avg_edge:>11.1%}")
    print(f"  {'Average Odds:':<22} {stats.avg_odds:>12.2f}")

    decision_scored = [b for b in bankroll.history if getattr(b, 'decision_snapshot', None)]
    if decision_scored:
        avg_decision = sum(float(b.decision_snapshot.get('score', 0.0)) for b in decision_scored) / len(decision_scored)
        avg_calibrated = sum(float(b.decision_snapshot.get('calibrated_prob', b.model_prob)) for b in decision_scored) / len(decision_scored)
        print(f"  {'Decision Avg Score:':<22} {avg_decision:>12.3f}")
        print(f"  {'Calibrated Prob Avg:':<22} {avg_calibrated:>11.1%}")

        grade_counts = {}
        regime_counts = {}
        for bet in decision_scored:
            snap = bet.decision_snapshot or {}
            grade = str(snap.get('grade', '--'))
            regime = str(snap.get('market_regime', '--'))
            grade_counts[grade] = grade_counts.get(grade, 0) + 1
            regime_counts[regime] = regime_counts.get(regime, 0) + 1
        print(f"  {'Decision Grades:':<22} " + '  '.join(f"{k}:{v}" for k, v in sorted(grade_counts.items())))
        print(f"  {'Market Regimes:':<22} " + '  '.join(f"{k}:{v}" for k, v in sorted(regime_counts.items())))

    # By confidence tier
    if stats.by_confidence:
        print(f"\n  {'─' * 50}")
        print(f"  {'BY CONFIDENCE TIER':^50}")
        print(f"  {'─' * 50}")
        for conf in ('high', 'medium', 'low'):
            if conf in stats.by_confidence:
                c = stats.by_confidence[conf]
                emoji = {'high': '🟢', 'medium': '🟡', 'low': '🟠'}[conf]
                print(f"  {emoji} {conf.upper():<7} | Bets: {c['bets']:>3} | "
                      f"WR: {c['win_rate']:.0%} | P&L: ¥{c['profit']:+.0f} | "
                      f"ROI: {c['roi']:+.1%}")

    # Bet history
    if bankroll.history:
        ui.section("Bet History")
        headers = ['Date', 'Match', 'Type', 'Odds', 'Stake', 'Result', 'P&L']
        rows = []
        for bet in bankroll.history[-30:]:  # last 30
            result_str = bet.result or '⏳ pending'
            profit_str = f"¥{bet.profit:+.0f}" if bet.profit is not None else '--'
            decision_grade = (bet.decision_snapshot or {}).get('grade', '--')
            rows.append([
                bet.date, bet.match[:25], bet.bet_type,
                f"{bet.odds:.2f}", f"¥{bet.stake:.0f}",
                f"{result_str}/{decision_grade}", profit_str,
            ])
        ui.table(headers, rows, title=f'Last {min(30, len(bankroll.history))} Bets')

    if decision_scored:
        ui.section("Decision Layers")
        headers = ['Match', 'Grade', 'Score', 'Regime', 'Raw Edge', 'Cal Edge', 'CLV']
        rows = []
        for bet in decision_scored[-20:]:
            ds = bet.decision_snapshot or {}
            rs = bet.review_snapshot or {}
            rows.append([
                bet.match[:28],
                str(ds.get('grade', '--')),
                f"{float(ds.get('score', 0.0)):.3f}",
                str(ds.get('market_regime', '--')),
                f"{float(ds.get('raw_edge', bet.edge)):+.1%}" if ds.get('raw_edge') is not None else '--',
                f"{float(ds.get('calibrated_edge', 0.0)):+.1%}" if ds.get('calibrated_edge') is not None else '--',
                f"{float(rs.get('clv', 0.0)):+.1%}" if rs.get('clv') is not None else '--',
            ])
        ui.table(headers, rows, title='Recent Decision Snapshots')

    # Equity curve (simple ASCII plot)
    if stats.equity_curve and len(stats.equity_curve) > 1:
        ui.section("Equity Curve")
        values = stats.equity_curve
        width = 50
        min_val = min(values)
        max_val = max(values)
        range_val = max_val - min_val or 1

        # Show last N points
        n_show = min(len(values), 60)
        step = max(1, len(values) // n_show)
        display = values[::step]
        if display[-1] != values[-1]:
            display.append(values[-1])

        for i, val in enumerate(display):
            bar_len = int((val - min_val) / range_val * width)
            bar = '█' * bar_len
            marker = '●' if i == len(display) - 1 else ''
            print(f"  ¥{val:>8.0f} │{bar}{marker}")


def _determine_ticket_result(bet, result):
    if bet.bet_type == 'home':
        return 'win' if result.is_home_win else 'loss'
    if bet.bet_type == 'away':
        return 'win' if result.is_away_win else 'loss'
    if bet.bet_type == 'draw':
        return 'win' if result.is_draw else 'loss'
    if bet.bet_type.startswith('rspf_'):
        rspf_map = {
            'rspf_home': 'win' if result.rqspf_result == '胜' else 'loss',
            'rspf_draw': 'win' if result.rqspf_result == '平' else 'loss',
            'rspf_away': 'win' if result.rqspf_result == '负' else 'loss',
        }
        return rspf_map.get(bet.bet_type)
    return None


def _settle_parlay_bet(bet, result_map):
    if not bet.legs:
        return None

    statuses = []
    normalized_legs = []
    total_odds = 1.0

    for leg in bet.legs:
        leg_copy = dict(leg)
        match_key = leg_copy.get('match')
        leg_result = result_map.get(match_key) if match_key else None
        if not leg_result:
            return None

        selection = type('LegBet', (), {'bet_type': leg_copy.get('bet_type', '')})()
        ticket_result = _determine_ticket_result(selection, leg_result)
        if ticket_result is None:
            return None

        leg_copy['status'] = ticket_result
        normalized_legs.append(leg_copy)
        statuses.append(ticket_result)

        try:
            total_odds *= float(leg_copy.get('odds', 1.0) or 1.0)
        except (TypeError, ValueError):
            total_odds *= 1.0

    bet.legs = normalized_legs

    if any(status == 'loss' for status in statuses):
        return 'loss'
    if all(status == 'push' for status in statuses):
        bet.odds = 1.0
        return 'push'

    win_product = 1.0
    active_legs = 0
    for leg in normalized_legs:
        status = leg.get('status')
        try:
            leg_odds = float(leg.get('odds', 1.0) or 1.0)
        except (TypeError, ValueError):
            leg_odds = 1.0
        if status == 'win':
            active_legs += 1
            win_product *= leg_odds
        elif status == 'half_win':
            active_legs += 1
            win_product *= (1.0 + (leg_odds - 1.0) / 2.0)
        elif status == 'half_loss':
            active_legs += 1
            win_product *= 0.5
        elif status == 'push':
            continue

    if active_legs == 0:
        bet.odds = 1.0
        return 'push'

    bet.odds = max(1.0, win_product)
    if any(status == 'half_loss' for status in statuses):
        return 'half_loss'
    if any(status == 'half_win' for status in statuses):
        return 'half_win'
    return 'win'


def cmd_fetch_results(args, bankroll: Bankroll, predictor: PoissonPredictor):
    """Fetch match results with the unified result store."""
    ui.header("Fetching Match Results", "竞彩 API / 传统足彩桥 / 本地缓存 / 内置已知赛果")

    try:
        from result_store import fetch_live_results_with_fallback
        results = fetch_live_results_with_fallback()
        src_label = "result_store"
        ui.success(f"Fetched {len(results)} finished match(es) [{src_label}]")
    except Exception as e:
        ui.error(f"Failed to fetch results: {e}")
        return

    if not results:
        ui.info("No finished matches found. "
                "You can still add a manual cache result via results_fetcher.add_manual_result().")
        return

    # Display results
    print()
    for r in results:
        # Use English names when Chinese names are empty (WebSearch/cache source)
        home_display = r.home_chs if r.home_chs else r.home
        away_display = r.away_chs if r.away_chs else r.away
        lot_id = r.lottery_id if r.lottery_id else "—"
        print(f"  {lot_id:<6} | {home_display} {r.home_score}-{r.away_score} {away_display}")
        if r.spf_sp > 0:
            print(f"           SPF: {r.spf_result} @{r.spf_sp:.2f} | "
                  f"RQSPF({r.goal:+d}): {r.rqspf_result} @{r.rqspf_sp:.2f}")
        else:
            print(f"           SPF: {r.spf_result} | "
                  f"RQSPF({r.goal:+d}): {r.rqspf_result} [缓存数据, 无赔率]")
        if r.home_half_score or r.away_half_score:
            print(f"           HT: {r.home_half_score}-{r.away_half_score} | "
                  f"BF: {r.bf_result} | Updated: {r.finished_at[:16]}")
        else:
            print(f"           Date: {r.date or r.finished_at or '?'}")
        print()

    # Try to match against pending bets
    pending = [b for b in bankroll.history if b.result is None]
    if not pending:
        ui.info("No pending bets to match.")
        return

    result_map = map_results_to_bets(results, pending)
    matched = 0
    matched_results = []
    for bet in pending:
        key = bet.match
        if key in result_map:
            r = result_map[key]
            bet_result = _determine_ticket_result(bet, r)
            if bet_result is None:
                continue
            if not args.dry_run:
                try:
                    bankroll.settle_bet(bet, bet_result)
                    matched += 1
                    matched_results.append(r)
                    profit_str = f"¥{bet.profit:+.0f}" if bet.profit is not None else "--"
                    emoji = "✅" if bet_result == 'win' else "❌"
                    print(f"  {emoji} Settled: {bet.match} → {bet_result} ({profit_str})")
                except ValueError as e:
                    print(f"  ⚠️  Failed to settle {bet.match}: {e}")
            else:
                print(f"  🔍 [DRY RUN] {bet.match} → would settle as {bet_result} "
                      f"({r.spf_result} {r.home_score}-{r.away_score})")

    for bet in pending:
        if bet.result is not None:
            continue
        if not (bet.market == 'parlay' or bet.bet_type.startswith('parlay')):
            continue
        parlay_result = _settle_parlay_bet(bet, result_map)
        if parlay_result is None:
            continue
        if args.dry_run:
            print(f"  🔍 [DRY RUN] {bet.match} → would settle as {parlay_result} [parlay]")
            continue
        try:
            bankroll.settle_bet(bet, parlay_result)
            matched += 1
            for leg in bet.legs:
                match_key = leg.get('match')
                if match_key and match_key in result_map:
                    matched_results.append(result_map[match_key])
            profit_str = f"¥{bet.profit:+.0f}" if bet.profit is not None else "--"
            emoji = "✅" if parlay_result == 'win' else "❌"
            print(f"  {emoji} Settled parlay: {bet.match} → {parlay_result} ({profit_str})")
        except ValueError as e:
            print(f"  ⚠️  Failed to settle parlay {bet.match}: {e}")

    if args.dry_run:
        would_settle = sum(
            1 for bet in pending
            if (
                (bet.match in result_map and _determine_ticket_result(bet, result_map[bet.match]) is not None)
                or ((bet.market == 'parlay' or bet.bet_type.startswith('parlay')) and _settle_parlay_bet(bet, result_map) is not None)
            )
        )
        ui.info(f"Dry run — {len(pending)} pending, {would_settle} would settle. "
                "Re-run without --dry-run to apply.")
    elif matched:
        ui.success(f"Auto-settled {matched} bet(s). "
                   f"Bankroll: ¥{bankroll.current_capital:,.0f}")
    else:
        ui.info("No pending bets matched API results (parlay legs need manual check).")

    # Save
    if not args.dry_run and matched:
        bankroll.save()
        # Auto-update ELO ratings from settled results.
        _auto_update_elo_from_results(predictor, matched_results)

    # Show ELO changes
    if not args.dry_run and matched:
        ui.info(f"ELO ratings auto-updated from {len(results)} result(s).")


def _auto_update_elo_from_results(predictor: PoissonPredictor, results):
    """Update team ELO ratings based on settled match results."""
    from core import write_json_atomically

    updated = 0
    seen = set()
    for r in results:
        if not hasattr(r, 'home') or not hasattr(r, 'away'):
            continue
        key = (r.home, r.away, getattr(r, 'home_score', None), getattr(r, 'away_score', None))
        if key in seen:
            continue
        seen.add(key)
        try:
            result = ('home' if r.is_home_win else 'away' if r.is_away_win
                      else 'draw' if r.is_draw else None)
            if result is None:
                continue
            predictor.update_elo(r.home, r.away, result, neutral_venue=True, k_factor=20.0)
            updated += 1
        except Exception as e:
            print(f"  ⚠️  ELO update failed for {r.home} vs {r.away}: {e}")

    if updated:
        teams_path = os.path.join(os.path.dirname(__file__), 'data', 'teams.json')
        try:
            data = predictor.serialize_teams_payload()
            write_json_atomically(teams_path, data, backup=True)
            print(f"  💾 ELO ratings saved to {teams_path}")
        except Exception as e:
            print(f"  ⚠️  Failed to persist ELO updates: {e}")


def cmd_settle(args, bankroll: Bankroll):
    """Interactively settle pending bets."""
    pending = [b for b in bankroll.history if b.result is None]
    if not pending:
        ui.success("No pending bets to settle.")
        return

    ui.header("Settle Pending Bets", f"{len(pending)} pending")

    for i, bet in enumerate(pending):
        print(f"\n  [{i+1}/{len(pending)}] {bet.date} | {bet.match} | "
              f"{bet.bet_type} @ {bet.odds:.2f}")
        print(f"  Stake: ¥{bet.stake:.0f} | Model prob: {bet.model_prob:.1%} | "
              f"Expected edge: {bet.model_prob * bet.odds - 1:.1%}")
        print(f"  Confidence: {bet.confidence} | Market: {bet.market}")

        result = input("  Result (win/loss/push/half_win/half_loss/skip): ").strip().lower()

        if result in ('win', 'loss', 'push', 'half_win', 'half_loss'):
            try:
                bankroll.settle_bet(bet, result)
                print(f"  ✅ Settled as {result}. Profit: ¥{bet.profit:+.0f}")
            except ValueError as e:
                print(f"  ❌ {e}")
        else:
            print("  ⏭️  Skipped")

    stats = bankroll.stats()
    print(f"\n💰 Updated bankroll: ¥{bankroll.current_capital:,.0f} "
          f"({stats.growth:+.1%})")


def cmd_simulate(args):
    """Run Monte Carlo tournament simulation."""
    from simulator import TournamentSimulator

    n = args.n or 10000
    seed = args.seed or 42

    ui.header("Monte Carlo Tournament Simulation",
              f"{n:,} iterations | Seed: {seed}")

    predictor = PoissonPredictor()
    simulator = TournamentSimulator(predictor)

    import time
    start = time.time()

    # Progress tracking
    last_print = [0]

    def progress(i, total):
        now = time.time()
        if now - last_print[0] >= 0.3 or i == total:  # update at most ~3x/sec
            last_print[0] = now
            elapsed = now - start
            rate = i / elapsed if elapsed > 0 else 0
            eta = (total - i) / rate if rate > 0 else 0
            bar_len = 40
            filled = int(bar_len * i / total)
            bar = '█' * filled + '░' * (bar_len - filled)
            print(f"\r  [{bar}] {i:,}/{total:,} ({i/total:.0%}) | "
                  f"{rate:.0f} sim/s | ETA: {eta:.0f}s  ", end='', flush=True)

    print()
    results = simulator.simulate(n, progress_callback=progress, seed=seed)
    print()  # clear progress line

    elapsed = time.time() - start
    print(f"  ✅ Completed in {elapsed:.1f}s ({n/elapsed:.0f} sims/sec)")

    # Championship table
    champ_probs = results.championship_probs
    final_probs = results.final_probs
    semi_probs = results.semifinal_probs

    ui.championship_table(champ_probs, final_probs, semi_probs, top_n=args.top or 20,
                          title=f'Championship Probabilities ({n:,} simulations)')

    # Group advancement
    ui.section("Group Stage Advancement Probability")
    adv_probs = {t: c / n for t, c in results.group_advance_counts.items()}
    all_teams_data = predictor.teams
    for team_name in sorted(adv_probs, key=adv_probs.get, reverse=True):
        team_info = all_teams_data.get(team_name, {})
        group = team_info.get('group', '?')
        prob = adv_probs[team_name]
        bar_len = int(prob * 30)
        bar = '█' * bar_len + '░' * (30 - bar_len)
        print(f"  [{group}] {team_name:<22} {bar} {prob:.1%}")

    # Market comparison
    ui.section("Championship Market — Fair vs Implied Odds")
    fair_odds = results.fair_odds('championship')
    # Compare with typical futures odds (if we had them)
    top_teams = sorted(champ_probs.items(), key=lambda x: x[1], reverse=True)[:10]
    print(f"  {'Team':<20} {'Sim Prob':>8} {'Fair Odds':>9} {'Value?':>8}")
    print(f"  {'─'*50}")
    for team, prob in top_teams:
        fair = fair_odds.get(team, 999)
        print(f"  {team:<20} {prob:>7.1%} {fair:>8.1f} {'—':>8}")


def cmd_backtest(args):
    """Run backtesting on synthetic data."""
    from backtest import (BacktestEngine, generate_synthetic_matches, load_backtest_matches,
                          load_bankroll_settled_bets_as_backtest_matches,
                          load_bankroll_replay_report,
                          format_backtest_report,
                          format_bankroll_replay_report)

    n_matches = args.n or 200
    capital = args.capital

    ui.header("Backtesting Framework",
              f"¥{capital:,.0f} initial")

    real_data_path = args.data
    if args.backtest_from_bankroll:
        report = load_bankroll_replay_report('data/bankroll.json')
        print()
        print(format_bankroll_replay_report(report))
        replayable_matches = []
        try:
            replayable_matches = load_bankroll_settled_bets_as_backtest_matches('data/bankroll.json')
        except ValueError:
            replayable_matches = []
        if replayable_matches:
            print()
            print(f"  Replayable 1X2 settled wins/pushes subset also available: {len(replayable_matches)} "
                  f"({replayable_matches[0].date} → {replayable_matches[-1].date})")
        else:
            print()
            print("  Note: no trustworthy match-level replay subset available yet; "
                  "current bankroll contains no uniquely reconstructable settled 1X2 tickets.")
        return
    elif not real_data_path and os.path.exists('data/matches.json'):
        try:
            matches = load_backtest_matches('data/matches.json')
            real_data_path = 'data/matches.json'
            print(f"  Loaded {len(matches)} settled real matches from {real_data_path} "
                  f"({matches[0].date} → {matches[-1].date})")
        except ValueError:
            matches = generate_synthetic_matches(
                n_matches=n_matches,
                seed=args.seed or 42,
            )
            print(f"  data/matches.json has no settled rows; generated {len(matches)} synthetic matches "
                  f"({matches[0].date} → {matches[-1].date})")
    elif real_data_path:
        matches = load_backtest_matches(real_data_path)
        print(f"  Loaded {len(matches)} settled real matches from {real_data_path} "
              f"({matches[0].date} → {matches[-1].date})")
    else:
        matches = generate_synthetic_matches(
            n_matches=n_matches,
            seed=args.seed or 42,
        )
        print(f"  Generated {len(matches)} synthetic matches "
              f"({matches[0].date} → {matches[-1].date})")

    engine = BacktestEngine(initial_capital=capital, risk_profile=args.risk_profile)
    result = engine.run(matches, strategy='kelly')

    print()
    print(format_backtest_report(result))

    # Also compare strategies if requested
    if args.compare:
        ui.section("Strategy Comparison")
        strategies = ['kelly', 'flat']
        engine2 = BacktestEngine(initial_capital=capital)
        results = engine2.compare_strategies(matches, strategies=strategies)

        headers = ['Strategy', 'Return', 'Sharpe', 'Max DD', 'WR', 'Bets']
        rows = []
        for name, r in results.items():
            rows.append([
                name, f"{r.total_return:+.1%}", f"{r.sharpe_ratio:.3f}",
                f"{r.max_drawdown:.1%}", f"{r.win_rate:.0%}", str(r.total_bets),
            ])
        ui.table(headers, rows)


def cmd_export(args):
    """Export analysis to file."""
    from ui import export_html_report, export_markdown_report

    # Gather data
    _, bankroll, _, generator, _ = build_components(args)

    target_date = args.date or date.today().isoformat()
    result = generator.daily_picks(target_date)

    data = {
        'date': target_date,
        'bankroll': bankroll.current_capital,
        'bankroll_stats': vars(bankroll.stats()),
        'picks': result['picks'],
        'pass_matches': result['pass_matches'],
        'total_stake': result['total_stake'],
        'pending_bets': bankroll.pending_bets,
        'generated_at': datetime.now().isoformat(timespec='seconds'),
        'risk_profile': getattr(bankroll, 'risk_profile', 'unknown'),
        'strategy_version': 'v5',
        'source': 'daily_picks',
    }

    output_path = args.export
    if output_path.endswith('.html'):
        export_html_report(data, output_path)
    elif output_path.endswith('.md'):
        export_markdown_report(data, output_path)
    else:
        ui.error("Unsupported export format. Use .html or .md extension.")


def cmd_live(args, bankroll: Bankroll, detector: ValueDetector):
    """Show live API odds availability and best model edges."""
    detector.predictor.clear_identity_quarantine()
    live = get_live_matches(
        refresh=not args.offline,
        world_cup_only=not args.allow_non_world_cup,
        predictor=detector.predictor,
    )
    matches = live_matches_to_analyzer_matches(
        live,
        include_non_single=args.include_non_single,
        include_rspf=args.include_rspf,
    )
    value_bets = detector.analyze_matches(matches)

    ui.header(
        "Live Odds Snapshot",
        f"{len(live)} matches from API | Profile: {getattr(bankroll, 'risk_profile', 'unconfigured')}",
    )
    if detector.predictor.identity_quarantine:
        ui.warning(f"Identity quarantine: skipped {len(detector.predictor.identity_quarantine)} unresolved match rows")
    print(f"  Analyzer rows: {len(matches)} | include_rspf={args.include_rspf} | "
          f"include_non_single={args.include_non_single}")
    print()
    print(f"{'ID':<6} {'Date':<10} {'Match':<32} {'SPF':<18} {'SPF单关':<7} {'RSPF':<22} {'让球单关':<7}")
    for m in live:
        spf = "-"
        if m.spf_odds:
            spf = f"{m.spf_odds['home']:.2f}/{m.spf_odds['draw']:.2f}/{m.spf_odds['away']:.2f}"
        rspf = "-"
        if m.rspf_odds:
            rspf = f"{m.goal:+d}: {m.rspf_odds['home']:.2f}/{m.rspf_odds['draw']:.2f}/{m.rspf_odds['away']:.2f}"
        print(f"{m.lottery_id:<6} {m.date:<10} {m.match_name:<32} {spf:<18} "
              f"{str(m.single_spf):<7} {rspf:<22} {str(m.single_rqspf):<7}")

    if value_bets:
        ui.section(f"Live Value Candidates ({len(value_bets)})")
        for vb in value_bets[:args.top]:
            print(f"  {vb.date} {vb.match:<28} {vb.bet_type:<10} [{vb.market}] "
                  f"@{vb.odds:.2f} Edge={vb.edge:+.1%} Stake=¥{vb.recommended_stake:.0f}")


def cmd_profile(args, bankroll: Bankroll, applied_profile):
    """Show the active risk profile and decisive limits."""
    ui.header("Risk Profile", getattr(bankroll, 'risk_profile_label', 'unconfigured'))
    print(f"  Active:    {describe_profile(applied_profile)}")
    if applied_profile.notes:
        for note in applied_profile.notes:
            print(f"  Guardrail: {note}")
    print()
    print(f"  Kelly:      base={bankroll.KELLY_BASE:.2f}, max={bankroll.KELLY_MAX:.2f}, edge_scale={bankroll.KELLY_EDGE_SCALE:.2f}")
    print(f"  Single bet: high≤¥{bankroll.max_bet_for_confidence('high'):.0f}, "
          f"medium≤¥{bankroll.max_bet_for_confidence('medium'):.0f}, "
          f"low≤¥{bankroll.max_bet_for_confidence('low'):.0f}, "
          f"dynamic cap≤¥{bankroll.current_capital * bankroll.MAX_ABSOLUTE_BET_PCT:.0f}")
    print(f"  Exposure:   daily≤¥{bankroll.daily_exposure_limit():.0f}, "
          f"pending≤¥{bankroll.total_pending_exposure_limit():.0f}, "
          f"available pending≈¥{bankroll.available_total_pending_exposure():.0f}")


def _fmt_float(value, fmt: str = ".2f", none: str = "--") -> str:
    if value is None:
        return none
    return format(value, fmt)


def _fmt_pct(value, none: str = "--") -> str:
    if value is None:
        return none
    return f"{value:+.1%}"


def _parse_json_arg(raw: str, label: str):
    try:
        return json.loads(raw)
    except json.JSONDecodeError as e:
        raise ValueError(f"Invalid JSON for {label}: {e}") from e


def cmd_review_orders(args, bankroll: Bankroll, predictor: PoissonPredictor, detector: ValueDetector):
    """Re-evaluate pending orders against live odds."""
    predictor.clear_identity_quarantine()
    live = get_live_matches(
        refresh=not args.offline,
        world_cup_only=not args.allow_non_world_cup,
        predictor=predictor,
    )
    reviews = review_pending_orders(bankroll, predictor, detector, live, persist=not args.offline)

    ui.header("Pending Order Re-evaluation", f"{len(reviews)} pending orders")
    if not reviews:
        ui.success("No pending orders.")
        return

    total_stake = sum(r.bet.stake for r in reviews)
    raw_ev = sum((r.ev_at_bet or 0.0) for r in reviews)
    shr_ev = sum((r.bet.stake * r.edge_shrunk_at_bet) for r in reviews
                 if r.edge_shrunk_at_bet is not None)
    print(f"  Pending exposure: ¥{total_stake:.0f} ({total_stake / bankroll.current_capital:.1%})")
    print(f"  Raw model EV at ticket odds: ¥{raw_ev:+.1f}")
    print(f"  Market-shrunk EV at ticket odds: ¥{shr_ev:+.1f}")

    for r in reviews:
        b = r.bet
        print(f"\n  {'='*72}")
        print(f"  {b.bet_id or '-'} | {b.date} | {b.match} | {b.bet_type} [{b.market}]")
        print(f"  Ticket: @{b.odds:.2f} × ¥{b.stake:.0f} | "
              f"Current odds: {_fmt_float(r.current_odds)}")
        print(f"  Raw p={r.model_prob_raw:.2%} | fair={_fmt_float(r.fair_odds_raw)}")
        if r.model_prob_shrunk is not None and r.market_prob is not None:
            print(f"  Shrunk p={r.model_prob_shrunk:.2%} | Market p={r.market_prob:.2%}")
        print(f"  Edge(ticket/live): raw {_fmt_pct(r.edge_at_bet)} / {_fmt_pct(r.edge_live)}")
        if r.edge_shrunk_at_bet is not None:
            print(f"  Edge(ticket/live): shrunk {_fmt_pct(r.edge_shrunk_at_bet)} / "
                  f"{_fmt_pct(r.edge_shrunk_live)}")
        if r.clv is not None:
            print(f"  CLV vs current: {_fmt_pct(r.clv)} | Raw EV(ticket): ¥{r.ev_at_bet:+.1f}")
        if r.recommended_stake_raw is not None:
            conf = r.details.get('sizing_confidence_adjusted')
            suffix = f" ({conf} confidence)" if conf else ""
            print(f"  Current risk-adjusted stake suggestion: ¥{r.recommended_stake_raw:.0f}{suffix}")
        for w in r.warnings:
            print(f"  ⚠️  {w}")
        if args.brief:
            continue
        if 'legs' in r.details:
            for leg in r.details['legs']:
                print(f"    leg {leg['match']} {leg['bet_type']} goal={leg['goal']} "
                      f"@{leg['odds']:.2f} p={leg['model_prob_raw']:.1%} "
                      f"shr={leg['model_prob_shrunk']:.1%} edge={leg['edge_raw']:+.1%}")


def cmd_place_bet(args, bankroll: Bankroll):
    """Record a manually placed ticket in bankroll.json."""
    if not args.match or not args.bet_type or not args.odds or not args.stake or not args.model_prob:
        ui.error("--place-bet requires --match, --bet-type, --odds, --stake and --model-prob")
        return

    legs = []
    if args.legs_json:
        try:
            parsed = _parse_json_arg(args.legs_json, '--legs-json')
            if not isinstance(parsed, list):
                raise ValueError("--legs-json must decode to a JSON array")
            legs = [x for x in parsed if isinstance(x, dict)]
        except ValueError as e:
            ui.error(str(e))
            return

    book_snapshot = {}
    if args.book_snapshot_json:
        try:
            parsed = _parse_json_arg(args.book_snapshot_json, '--book-snapshot-json')
            if not isinstance(parsed, dict):
                raise ValueError("--book-snapshot-json must decode to a JSON object")
            book_snapshot = parsed
        except ValueError as e:
            ui.error(str(e))
            return

    detector = None
    predictor = None
    decision_snapshot = {}
    try:
        predictor = PoissonPredictor()
        predictor.strict_team_lookup = True
        detector = ValueDetector(predictor, bankroll, vig_method='shin')
        apply_risk_profile(bankroll, detector, requested_name=getattr(args, 'risk_profile', None))
        decision_snapshot = detector.build_manual_decision_snapshot(
            match=args.match,
            bet_type=args.bet_type,
            market=args.market,
            odds=args.odds,
            model_prob_raw=args.model_prob,
            confidence_hint=args.confidence,
            bet_date=args.date or date.today().isoformat(),
            book_snapshot=book_snapshot,
        )
    except Exception as e:
        decision_snapshot = {
            'scored_at': datetime.now().isoformat(timespec='seconds'),
            'score': 0.0,
            'grade': 'MANUAL',
            'action': 'manual',
            'market_regime': 'unknown',
            'reject_reason': f'manual snapshot fallback: {e}',
            'notes': ['manual placement fallback'],
            'raw_prob': args.model_prob,
            'calibrated_prob': args.model_prob,
            'strategy_version': 'v4',
        }

    bet = bankroll.place_bet(
        date=args.date or date.today().isoformat(),
        match=args.match,
        bet_type=args.bet_type,
        odds=args.odds,
        model_prob=args.model_prob,
        stake=args.stake,
        confidence=args.confidence,
        market=args.market,
        persist=True,
        notes=args.notes or '',
        legs=legs,
        book_snapshot=book_snapshot,
        decision_snapshot=decision_snapshot,
    )
    ui.success(f"Recorded bet {bet.bet_id}: {bet.date} | {bet.match} | "
               f"{bet.bet_type} @{bet.odds:.2f} × ¥{bet.stake:.0f}")
    print(f"  Edge: {bet.edge:+.1%} | Kelly fraction used: {bet.kelly_fraction:.3f}")
    print(f"  Decision: {decision_snapshot.get('grade', '--')} | "
          f"score={decision_snapshot.get('score', 0):.3f} | "
          f"regime={decision_snapshot.get('market_regime', '--')}")
    if decision_snapshot.get('recommended_stake_now') is not None:
        print(f"  Current modeled stake now: ¥{decision_snapshot.get('recommended_stake_now', 0):.0f}")
    print(f"  Pending exposure now: ¥{bankroll.pending_exposure:.0f}")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    _ensure_utf8_stdio()
    parser = argparse.ArgumentParser(
        description='World Cup 2026 Betting Analysis System v3.0',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python main.py                           Today's picks
  python main.py --date 2026-06-15         Specific date analysis
  python main.py --all                     All scheduled matches
  python main.py --stats                   Bankroll statistics
  python main.py --settle                  Settle pending bets
  python main.py --simulate                Tournament simulation (10k)
  python main.py --simulate -n 50000       Tournament (50k sims)
  python main.py --backtest                Backtest on synthetic data
  python main.py --backtest --compare      Compare strategies
  python main.py --export report.html      Export analysis
        """,
    )

    # Analysis commands
    parser.add_argument('--date', type=str, help='Analyze specific date (YYYY-MM-DD)')
    parser.add_argument('--all', action='store_true', help='Analyze all scheduled matches')
    parser.add_argument('--live', action='store_true', help='Use live Sporttery API odds instead of data/matches.json')
    parser.add_argument('--live-snapshot', action='store_true', help='Show live odds snapshot and value candidates')
    parser.add_argument('--offline', action='store_true', help='Use cached data/live/current_odds.json for live commands')
    parser.add_argument('--allow-non-world-cup', action='store_true',
                        help='Disable live World Cup whitelist filter (not recommended)')
    parser.add_argument('--include-rspf', action='store_true', default=True, help='Include RSPF handicap market in live analysis')
    parser.add_argument('--no-rspf', dest='include_rspf', action='store_false', help='Disable RSPF handicap market in live analysis')
    parser.add_argument('--include-non-single', action='store_true', help='Include markets that are not single-pass tradable')
    parser.add_argument('--use-context', action='store_true',
                        help='Enable form/injury/venue context enricher hooks for future enhanced flows')
    parser.add_argument('--review-orders', action='store_true', help='Re-evaluate pending orders against live odds')
    parser.add_argument('--place-bet', action='store_true', help='Record a manually placed bet into bankroll.json')
    parser.add_argument('--stats', action='store_true', help='Show bankroll statistics')
    parser.add_argument('--fetch-results', action='store_true',
                       help='Fetch match results from 竞彩 API and auto-settle matching bets')
    parser.add_argument('--dry-run', action='store_true',
                       help='Preview settlement without applying (use with --fetch-results)')
    parser.add_argument('--settle', action='store_true', help='Settle pending bets interactively')
    parser.add_argument('--show-profile', action='store_true', help='Show active risk profile and limits')
    parser.add_argument('--brief', action='store_true', help='Brief output (skip detailed analysis)')

    # Simulation
    parser.add_argument('--simulate', action='store_true',
                       help='Run Monte Carlo tournament simulation')
    parser.add_argument('-n', '--simulations', dest='n', type=int, default=None,
                       help='Number of simulations (default: 10000)')

    # Backtest
    parser.add_argument('--backtest', action='store_true',
                       help='Run backtesting on synthetic data')
    parser.add_argument('--data', type=str,
                       help='Backtest data JSON with settled real matches')
    parser.add_argument('--backtest-from-bankroll', action='store_true',
                        help='Run ticket replay analytics from bankroll history (not a historical market backtest)')
    parser.add_argument('--compare', action='store_true',
                       help='Compare multiple strategies in backtest')

    # Export
    parser.add_argument('--export', type=str, help='Export report (e.g., report.html, report.md)')

    # Parameters
    parser.add_argument('--init', '--capital', dest='capital', type=float,
                       default=_default_capital(), help='Initial bankroll (default: workspace settings)')
    parser.add_argument('--risk-profile', '--profile', dest='risk_profile',
                        choices=profile_choices(), default=None,
                        help='Risk profile override (workspace default: aggressive)')
    parser.add_argument('--seed', type=int, default=42,
                       help='Random seed for reproducibility')
    parser.add_argument('--top', type=int, default=20,
                       help='Show top N teams in simulation results')
    parser.add_argument('--match', type=str, help='Match name for --place-bet, e.g. "England vs Croatia"')
    parser.add_argument('--bet-type', type=str, help='Bet type for --place-bet: home/draw/away/rspf_home/...')
    parser.add_argument('--odds', type=float, help='Decimal odds for --place-bet')
    parser.add_argument('--stake', type=float, help='Stake amount for --place-bet')
    parser.add_argument('--model-prob', type=float, help='Model probability for --place-bet, e.g. 0.269')
    parser.add_argument('--confidence', type=str, default='low', choices=['high', 'medium', 'low'],
                        help='Confidence tier for --place-bet')
    parser.add_argument('--market', type=str, default='1X2', help='Market label for --place-bet')
    parser.add_argument('--notes', type=str, default='', help='Optional notes for --place-bet')
    parser.add_argument('--legs-json', type=str, default='',
                        help='Structured parlay legs JSON array for --place-bet')
    parser.add_argument('--book-snapshot-json', type=str, default='',
                        help='Book/odds snapshot JSON object for --place-bet')

    args = parser.parse_args()

    # --- Route to appropriate command ---
    if args.simulate:
        cmd_simulate(args)
    elif args.backtest or args.backtest_from_bankroll:
        cmd_backtest(args)
    elif args.export:
        cmd_export(args)
    else:
        # Initialize core components
        predictor, bankroll, detector, generator, applied_profile = build_components(args)

        if args.place_bet:
            cmd_place_bet(args, bankroll)
        elif args.fetch_results:
            cmd_fetch_results(args, bankroll, predictor)
        elif args.show_profile:
            cmd_profile(args, bankroll, applied_profile)
        elif args.review_orders:
            cmd_review_orders(args, bankroll, predictor, detector)
        elif args.live_snapshot:
            cmd_live(args, bankroll, detector)
        elif args.settle:
            cmd_settle(args, bankroll)
        elif args.stats:
            cmd_stats(args, bankroll)
        elif args.all:
            cmd_all(args, bankroll, detector)
        else:
            cmd_today(args, bankroll, generator)


if __name__ == '__main__':
    main()
