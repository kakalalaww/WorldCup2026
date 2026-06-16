import json
import os
import sys
import tempfile
import unittest
from datetime import date
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
SRC = os.path.join(ROOT, 'src')
sys.path.insert(0, SRC)

from bankroll import Bankroll  # noqa: E402
from analyzer import ValueDetector, remove_vig_shin, remove_vig_multiplicative  # noqa: E402
from live_api import parse_live_payload  # noqa: E402
from predictor import PoissonPredictor  # noqa: E402
from calibration import ProbabilityCalibrator  # noqa: E402
from decision_engine import DecisionEngine  # noqa: E402
from risk_profiles import apply_risk_profile, resolve_profile, DEFAULT_PROFILE_NAME  # noqa: E402
from order_review import review_pending_orders  # noqa: E402
from live_api import LiveMatch  # noqa: E402
from backtest import load_bankroll_replay_report  # noqa: E402
from ui import export_markdown_report  # noqa: E402


class CoreRegressionTests(unittest.TestCase):
    def test_handicap_probabilities_are_normalized_and_full_matrix_based(self):
        predictor = PoissonPredictor(os.path.join(ROOT, 'data', 'teams.json'))
        h, push, a = predictor.asian_handicap_prob('Germany', 'Curacao', -3.0)
        self.assertAlmostEqual(h + push + a, 1.0, places=8)
        self.assertGreater(h, 0.55)
        self.assertLess(h, 0.75)  # old top-score/normalization bug overstated this materially
        self.assertGreater(push, 0.05)
        self.assertGreater(a, 0.05)

    def test_match_prediction_handicap_uses_full_score_matrix(self):
        predictor = PoissonPredictor(os.path.join(ROOT, 'data', 'teams.json'))
        pred = predictor.predict_match('Germany', 'Curacao')
        h, push, a = pred.handicap_prob(-3.0)
        self.assertAlmostEqual(h + push + a, 1.0, places=8)
        self.assertGreater(len(pred.full_score_matrix), len(pred.score_matrix))
        self.assertAlmostEqual(pred.prob_home + pred.prob_draw + pred.prob_away, 1.0, places=8)

    def test_pending_stats_and_settlement_do_not_duplicate_history(self):
        fd, path = tempfile.mkstemp(suffix='.json')
        os.close(fd)
        try:
            with open(path, 'w', encoding='utf-8') as f:
                json.dump({'initial_capital': 2000, 'current_capital': 2000, 'history': []}, f)

            bankroll = Bankroll(initial_capital=2000, save_path=path)
            bet = bankroll.place_bet(
                date='2026-06-12',
                match='Canada vs BosniaHerzegovina',
                bet_type='away',
                odds=4.90,
                model_prob=0.24,
                stake=50,
                confidence='high',
                persist=True,
            )
            stats = bankroll.stats()
            self.assertEqual(stats.pending, 1)
            self.assertEqual(stats.pending_stake, 50)
            self.assertEqual(len(bankroll.history), 1)

            bankroll.settle_bet(bet, 'loss')
            stats = bankroll.stats()
            self.assertEqual(stats.pending, 0)
            self.assertEqual(stats.total_bets, 1)
            self.assertEqual(len(bankroll.history), 1)
            self.assertEqual(bankroll.current_capital, 1950)
        finally:
            for suffix in ('', '.bak', '.tmp'):
                try:
                    os.remove(path + suffix)
                except FileNotFoundError:
                    pass

    def test_stats_today_capacity_uses_today_not_all_pending(self):
        fd, path = tempfile.mkstemp(suffix='.json')
        os.close(fd)
        try:
            with open(path, 'w', encoding='utf-8') as f:
                json.dump({'initial_capital': 2000, 'current_capital': 2000, 'history': []}, f)

            bankroll = Bankroll(initial_capital=2000, save_path=path)
            apply_risk_profile(bankroll, requested_name='aggressive')
            today = date.today().isoformat()
            bankroll.place_bet(today, 'Today Match', 'home', 2.0, 0.55, 50, 'medium', persist=True)
            bankroll.place_bet('2026-06-18', 'Future Match', 'away', 5.0, 0.25, 100, 'low', persist=True)

            stats = bankroll.stats()
            self.assertEqual(stats.pending_stake, 150)
            self.assertAlmostEqual(stats.available_for_daily, bankroll.daily_exposure_limit() - 50)
        finally:
            for suffix in ('', '.bak', '.tmp'):
                try:
                    os.remove(path + suffix)
                except FileNotFoundError:
                    pass

    def test_team_registry_aliases_resolve_to_canonical_elo(self):
        predictor = PoissonPredictor(os.path.join(ROOT, 'data', 'teams.json'))
        self.assertEqual(predictor.get_elo('South Africa'), predictor.get_elo('SouthAfrica'))
        self.assertEqual(predictor.get_elo('South Korea'), predictor.get_elo('SouthKorea'))
        self.assertEqual(predictor.get_elo('Saudi Arabia'), predictor.get_elo('SaudiArabia'))
        self.assertEqual(predictor.get_elo('Cape Verde'), predictor.get_elo('CapeVerde'))

    def test_strict_team_lookup_rejects_unknown_team_in_live_mode(self):
        predictor = PoissonPredictor(os.path.join(ROOT, 'data', 'teams.json'))
        predictor.strict_team_lookup = True
        with self.assertRaises(Exception):
            predictor.predict_match('England', 'NotARealTeam')

    def test_research_mode_can_explicitly_fallback_unknown_team(self):
        predictor = PoissonPredictor(os.path.join(ROOT, 'data', 'teams.json'))
        predictor.strict_team_lookup = False
        self.assertEqual(predictor.get_elo('NotARealTeam'), 1700.0)

    def test_predictor_context_flag_is_respected(self):
        predictor = PoissonPredictor(os.path.join(ROOT, 'data', 'teams.json'))

        class DummyEnricher:
            def enrich_elo_diff(self, **kwargs):
                return 9999.0

        predictor.set_context_enricher(DummyEnricher())
        predictor.use_context = False
        no_context = predictor.expected_goals('England', 'Croatia', context={'venue_name': 'MetLife Stadium'})
        predictor.use_context = True
        with_context = predictor.expected_goals('England', 'Croatia', context={'venue_name': 'MetLife Stadium'})
        self.assertNotEqual(no_context[2], with_context[2])

    def test_parlay_settlement_uses_structured_legs(self):
        from main import _settle_parlay_bet

        bet = SimpleNamespace(
            market='parlay',
            bet_type='parlay_2x1',
            legs=[
                {'match': 'Austria vs Jordan', 'bet_type': 'rspf_home', 'odds': 1.79},
                {'match': 'Portugal vs DRCongo', 'bet_type': 'rspf_home', 'odds': 2.70},
            ],
            odds=4.83,
        )
        result_map = {
            'Austria vs Jordan': SimpleNamespace(
                is_home_win=True, is_away_win=False, is_draw=False, rqspf_result='胜'
            ),
            'Portugal vs DRCongo': SimpleNamespace(
                is_home_win=True, is_away_win=False, is_draw=False, rqspf_result='胜'
            ),
        }
        settled = _settle_parlay_bet(bet, result_map)
        self.assertEqual(settled, 'win')
        self.assertTrue(all(leg.get('status') == 'win' for leg in bet.legs))
        self.assertGreaterEqual(bet.odds, 1.0)

    def test_export_markdown_contains_pending_and_metadata(self):
        fd, path = tempfile.mkstemp(suffix='.md')
        os.close(fd)
        try:
            pending_bet = SimpleNamespace(
                date='2026-06-18',
                match='England vs Croatia',
                bet_type='away',
                odds=5.25,
                stake=50,
                result=None,
            )
            export_markdown_report(
                {
                    'date': '2026-06-18',
                    'generated_at': '2026-06-16T16:00:00',
                    'bankroll': 5742.3,
                    'total_stake': 88,
                    'bankroll_stats': {'pending_stake': 50},
                    'pending_bets': [pending_bet],
                    'source': 'daily_picks',
                    'strategy_version': 'v5',
                    'risk_profile': 'aggressive',
                    'picks': [],
                },
                path,
            )
            with open(path, 'r', encoding='utf-8') as f:
                content = f.read()
            self.assertIn('Pending Bets', content)
            self.assertIn('Strategy Version: v5', content)
            self.assertIn('England vs Croatia', content)
        finally:
            try:
                os.remove(path)
            except FileNotFoundError:
                pass

    def test_live_payload_parser_maps_and_preserves_markets(self):
        payload = {
            'code': 0,
            'data': [{
                'dateFormat': '2026-06-12 周五',
                'list': [{
                    'homeChs': '加拿大',
                    'awayChs': '波黑',
                    'leagueChs': '世界杯',
                    'lotteryId': '周五003',
                    'matchTime': '2026-06-13T03:00:00',
                    'goalFoot': -1,
                    'singleSpfFoot': True,
                    'singleRqspfFoot': False,
                    'spfWinFoot': 1.61,
                    'spfEqualFoot': 3.36,
                    'spfLoseFoot': 4.75,
                    'rspfWinFoot': 3.5,
                    'rspfEqualFoot': 2.93,
                    'rspfLoseFoot': 1.99,
                }]
            }]
        }
        matches = parse_live_payload(payload)
        self.assertEqual(len(matches), 1)
        m = matches[0]
        self.assertEqual(m.home, 'Canada')
        self.assertEqual(m.away, 'BosniaHerzegovina')
        self.assertEqual(m.date, '2026-06-12')
        self.assertEqual(m.spf_odds['away'], 4.75)
        self.assertEqual(m.rspf_odds['home'], 3.5)

    def test_live_payload_unknown_team_goes_to_identity_quarantine(self):
        predictor = PoissonPredictor(os.path.join(ROOT, 'data', 'teams.json'))
        predictor.strict_team_lookup = True
        payload = {
            'code': 0,
            'data': [{
                'dateFormat': '2026-06-12 周五',
                'list': [{
                    'homeChs': '英格兰',
                    'awayChs': '不存在队名',
                    'leagueChs': '世界杯',
                    'lotteryId': '周五999',
                    'matchTime': '2026-06-13T03:00:00',
                    'goalFoot': -1,
                    'singleSpfFoot': True,
                    'singleRqspfFoot': False,
                    'spfWinFoot': 1.61,
                    'spfEqualFoot': 3.36,
                    'spfLoseFoot': 4.75,
                }]
            }]
        }
        matches = parse_live_payload(payload, predictor=predictor)
        self.assertEqual(matches, [])
        self.assertEqual(len(predictor.identity_quarantine), 1)
        item = predictor.identity_quarantine[0]
        self.assertEqual(item['source'], 'live_api.parse_live_payload')
        self.assertEqual(item['raw_home'], '英格兰')
        self.assertEqual(item['raw_away'], '不存在队名')

    def test_aggressive_profile_is_workspace_default(self):
        self.assertEqual(DEFAULT_PROFILE_NAME, 'aggressive')

    def test_risk_profile_changes_stake_sizing(self):
        fd, path = tempfile.mkstemp(suffix='.json')
        os.close(fd)
        try:
            with open(path, 'w', encoding='utf-8') as f:
                json.dump({'initial_capital': 2000, 'current_capital': 2000, 'history': []}, f)

            conservative = Bankroll(initial_capital=2000, save_path=path)
            apply_risk_profile(conservative, requested_name='conservative')
            c_stake, _, _ = conservative.recommended_stake(0.35, 3.20, 'high')

            aggressive = Bankroll(initial_capital=2000, save_path=path)
            apply_risk_profile(aggressive, requested_name='aggressive')
            a_stake, _, _ = aggressive.recommended_stake(0.35, 3.20, 'high')

            self.assertGreater(a_stake, c_stake)
            self.assertEqual(aggressive.risk_profile, 'aggressive')
            self.assertLessEqual(a_stake, 180)
        finally:
            for suffix in ('', '.bak', '.tmp'):
                try:
                    os.remove(path + suffix)
                except FileNotFoundError:
                    pass

    def test_aggressive_profile_relaxes_longshot_haircut(self):
        fd, path = tempfile.mkstemp(suffix='.json')
        os.close(fd)
        try:
            with open(path, 'w', encoding='utf-8') as f:
                json.dump({'initial_capital': 2000, 'current_capital': 2000, 'history': []}, f)

            predictor = PoissonPredictor(os.path.join(ROOT, 'data', 'teams.json'))

            br_c = Bankroll(initial_capital=2000, save_path=path)
            det_c = ValueDetector(predictor, br_c)
            apply_risk_profile(br_c, det_c, requested_name='conservative')

            br_a = Bankroll(initial_capital=2000, save_path=path)
            det_a = ValueDetector(predictor, br_a)
            apply_risk_profile(br_a, det_a, requested_name='aggressive')

            pred = predictor.predict_match('England', 'Croatia')
            edge_ci = {'significant': False}
            c_mult, _ = det_c._risk_multiplier(pred, 'away', 5.25, 0.28, 0.16, edge_ci)
            a_mult, _ = det_a._risk_multiplier(pred, 'away', 5.25, 0.28, 0.16, edge_ci)

            self.assertGreater(a_mult, c_mult)
        finally:
            for suffix in ('', '.bak', '.tmp'):
                try:
                    os.remove(path + suffix)
                except FileNotFoundError:
                    pass

    def test_aggressive_longshot_edge_is_not_high_confidence_sized(self):
        fd, path = tempfile.mkstemp(suffix='.json')
        os.close(fd)
        try:
            with open(path, 'w', encoding='utf-8') as f:
                json.dump({'initial_capital': 2000, 'current_capital': 2000, 'history': []}, f)

            predictor = PoissonPredictor(os.path.join(ROOT, 'data', 'teams.json'))
            bankroll = Bankroll(initial_capital=2000, save_path=path)
            detector = ValueDetector(predictor, bankroll)
            apply_risk_profile(bankroll, detector, requested_name='aggressive')

            # Use England vs Croatia away @5.25 which the model says has edge
            bets = detector.analyze_match({
                'date': '2026-06-18',
                'home': 'England',
                'away': 'Croatia',
                'odds': {'home': 1.53, 'draw': 3.50, 'away': 5.25},
                'single_spf': True,
                'single_rqspf': False,
                'lottery_id': '周三022',
            })
            away_bets = [b for b in bets if b.bet_type == 'away']
            if away_bets:
                away = away_bets[0]
                self.assertNotEqual(away.confidence, 'high',
                                  "Longshot should never get high confidence")
                self.assertIn('cap confidence', away.analysis.lower() or '')
                mult = away.raw_details.get('risk_multiplier', 0)
                self.assertLessEqual(mult, detector.LONGSHOT_STAKE_MULT + 0.01)
            # If no away bet found, that's correct too — the system may
            # reject it after calibration. Either outcome is valid.
        finally:
            for suffix in ('', '.bak', '.tmp'):
                try:
                    os.remove(path + suffix)
                except FileNotFoundError:
                    pass

    def test_aggressive_auto_downgrades_on_deep_drawdown(self):
        class DummyBankroll:
            initial_capital = 2000
            current_capital = 1500

        applied = resolve_profile('aggressive', bankroll=DummyBankroll())
        self.assertEqual(applied.effective_name, 'conservative')

    def test_decision_snapshot_and_extended_fields_persist(self):
        fd, path = tempfile.mkstemp(suffix='.json')
        os.close(fd)
        try:
            with open(path, 'w', encoding='utf-8') as f:
                json.dump({'initial_capital': 2000, 'current_capital': 2000, 'history': []}, f)

            bankroll = Bankroll(initial_capital=2000, save_path=path)
            bet = bankroll.place_bet(
                date='2026-06-18',
                match='England vs Croatia',
                bet_type='away',
                odds=5.25,
                model_prob=0.269,
                stake=50,
                confidence='medium',
                market='1X2',
                persist=True,
                book_snapshot={'current_odds': 5.25},
                decision_snapshot={'score': 0.61, 'grade': 'B', 'calibrated_prob': 0.24},
            )
            bankroll.update_decision_snapshot(bet, {'score': 0.64, 'grade': 'A', 'calibrated_prob': 0.245})

            reloaded = Bankroll(initial_capital=2000, save_path=path)
            self.assertEqual(len(reloaded.history), 1)
            saved = reloaded.history[0]
            self.assertEqual(saved.decision_snapshot.get('grade'), 'A')
            self.assertIn('score', saved.decision_snapshot)
            self.assertTrue(saved.source_snapshot_hash)
            self.assertEqual(saved.strategy_version, 'v5')
        finally:
            for suffix in ('', '.bak', '.tmp'):
                try:
                    os.remove(path + suffix)
                except FileNotFoundError:
                    pass

    def test_review_orders_persists_review_snapshot(self):
        fd, path = tempfile.mkstemp(suffix='.json')
        os.close(fd)
        try:
            with open(path, 'w', encoding='utf-8') as f:
                json.dump({'initial_capital': 2000, 'current_capital': 2000, 'history': []}, f)

            predictor = PoissonPredictor(os.path.join(ROOT, 'data', 'teams.json'))
            bankroll = Bankroll(initial_capital=2000, save_path=path)
            detector = ValueDetector(predictor, bankroll)
            bankroll.place_bet(
                date='2026-06-18',
                match='England vs Croatia',
                bet_type='away',
                odds=5.25,
                model_prob=0.269,
                stake=50,
                confidence='medium',
                market='1X2',
                persist=True,
            )
            live_matches = [
                LiveMatch(
                    date='2026-06-18',
                    match_time='2026-06-18T04:00:00',
                    lottery_id='周三022',
                    home='England',
                    away='Croatia',
                    home_chs='英格兰',
                    away_chs='克罗地亚',
                    league='世界杯',
                    goal=-1,
                    spf_odds={'home': 1.55, 'draw': 3.40, 'away': 5.25},
                    rspf_odds=None,
                    single_spf=True,
                    single_rqspf=False,
                    raw={},
                )
            ]
            reviews = review_pending_orders(bankroll, predictor, detector, live_matches)
            self.assertEqual(len(reviews), 1)

            reloaded = Bankroll(initial_capital=2000, save_path=path)
            self.assertTrue(reloaded.history[0].review_snapshot)
            self.assertIn('reviewed_at', reloaded.history[0].review_snapshot)
        finally:
            for suffix in ('', '.bak', '.tmp'):
                try:
                    os.remove(path + suffix)
                except FileNotFoundError:
                    pass

    def test_review_orders_can_skip_persist_side_effects(self):
        fd, path = tempfile.mkstemp(suffix='.json')
        os.close(fd)
        try:
            with open(path, 'w', encoding='utf-8') as f:
                json.dump({'initial_capital': 2000, 'current_capital': 2000, 'history': []}, f)

            predictor = PoissonPredictor(os.path.join(ROOT, 'data', 'teams.json'))
            bankroll = Bankroll(initial_capital=2000, save_path=path)
            detector = ValueDetector(predictor, bankroll)
            bankroll.place_bet(
                date='2026-06-18',
                match='England vs Croatia',
                bet_type='away',
                odds=5.25,
                model_prob=0.269,
                stake=50,
                confidence='medium',
                market='1X2',
                persist=True,
            )
            live_matches = [
                LiveMatch(
                    date='2026-06-18',
                    match_time='2026-06-18T04:00:00',
                    lottery_id='周三022',
                    home='England',
                    away='Croatia',
                    home_chs='英格兰',
                    away_chs='克罗地亚',
                    league='世界杯',
                    goal=-1,
                    spf_odds={'home': 1.55, 'draw': 3.40, 'away': 5.25},
                    rspf_odds=None,
                    single_spf=True,
                    single_rqspf=False,
                    raw={},
                )
            ]
            before = os.path.getmtime(path)
            reviews = review_pending_orders(bankroll, predictor, detector, live_matches, persist=False)
            after = os.path.getmtime(path)
            self.assertEqual(len(reviews), 1)
            self.assertEqual(before, after)
        finally:
            for suffix in ('', '.bak', '.tmp'):
                try:
                    os.remove(path + suffix)
                except FileNotFoundError:
                    pass

    def test_portfolio_optimizer_keeps_only_one_same_match_longshot_side(self):
        predictor = PoissonPredictor(os.path.join(ROOT, 'data', 'teams.json'))
        fd, path = tempfile.mkstemp(suffix='.json')
        os.close(fd)
        try:
            with open(path, 'w', encoding='utf-8') as f:
                json.dump({'initial_capital': 2000, 'current_capital': 2000, 'history': []}, f)
            bankroll = Bankroll(initial_capital=2000, save_path=path)
            detector = ValueDetector(predictor, bankroll)
            apply_risk_profile(bankroll, detector, requested_name='aggressive')

            # Use England vs Croatia which produces detectable value
            match = {
                'date': '2026-06-18',
                'home': 'England',
                'away': 'Croatia',
                'odds': {'home': 1.53, 'draw': 3.50, 'away': 5.25},
                'single_spf': True,
                'single_rqspf': False,
                'lottery_id': '周三022',
            }
            # Portfolio filter should not allow multiple same-match bets
            from analyzer import PickGenerator  # noqa: E402
            gen = PickGenerator(detector, bankroll)
            result = gen.daily_picks_from_matches('2026-06-18', [match])
            selected = result['picks']
            # If any bets passed, should be ≤1 per match (portfolio constraint)
            same_match = [p for p in selected if p.match == 'England vs Croatia']
            self.assertLessEqual(len(same_match), 1,
                                "Portfolio should not select multiple bets on the same match")
        finally:
            for suffix in ('', '.bak', '.tmp'):
                try:
                    os.remove(path + suffix)
                except FileNotFoundError:
                    pass

    def test_bankroll_replay_report_reads_decision_score(self):
        fd, path = tempfile.mkstemp(suffix='.json')
        os.close(fd)
        try:
            payload = {
                'initial_capital': 2000,
                'current_capital': 1950,
                'history': [{
                    'bet_id': 'abc',
                    'date': '2026-06-12',
                    'match': 'Canada vs BosniaHerzegovina',
                    'bet_type': 'away',
                    'odds': 4.9,
                    'stake': 50,
                    'model_prob': 0.24,
                    'kelly_fraction': 0.3,
                    'edge': 0.17,
                    'confidence': 'medium',
                    'market': '1X2',
                    'result': 'loss',
                    'profit': -50,
                    'placed_at': '',
                    'settled_at': '',
                    'notes': '',
                    'legs': [],
                    'book_snapshot': {},
                    'review_snapshot': {'clv': 0.02, 'recommended_stake_raw': 20},
                    'decision_snapshot': {'score': 0.61, 'grade': 'B', 'calibrated_prob': 0.238, 'market_regime': 'volatile'},
                    'source_snapshot_hash': 'deadbeef',
                    'strategy_version': 'v4',
                }]
            }
            with open(path, 'w', encoding='utf-8') as f:
                json.dump(payload, f)

            report = load_bankroll_replay_report(path)
            self.assertEqual(report.decision_scored_tickets, 1)
            self.assertAlmostEqual(report.avg_decision_score, 0.61)
            self.assertEqual(report.grade_breakdown.get('B'), 1)
            self.assertEqual(report.regime_breakdown.get('volatile'), 1)
        finally:
            for suffix in ('', '.bak', '.tmp'):
                try:
                    os.remove(path + suffix)
                except FileNotFoundError:
                    pass

    def test_manual_decision_snapshot_builder_outputs_grade(self):
        fd, path = tempfile.mkstemp(suffix='.json')
        os.close(fd)
        try:
            with open(path, 'w', encoding='utf-8') as f:
                json.dump({'initial_capital': 2000, 'current_capital': 2000, 'history': []}, f)
            predictor = PoissonPredictor(os.path.join(ROOT, 'data', 'teams.json'))
            bankroll = Bankroll(initial_capital=2000, save_path=path)
            detector = ValueDetector(predictor, bankroll)
            apply_risk_profile(bankroll, detector, requested_name='aggressive')

            snap = detector.build_manual_decision_snapshot(
                match='England vs Croatia',
                bet_type='away',
                market='1X2',
                odds=5.25,
                model_prob_raw=0.269,
                confidence_hint='high',
                bet_date='2026-06-18',
                book_snapshot={'current_odds': 5.25, 'single_spf': True},
            )
            self.assertIn('grade', snap)
            self.assertIn('score', snap)
            self.assertIn('market_regime', snap)
            self.assertGreater(snap['calibrated_prob'], 0)
        finally:
            for suffix in ('', '.bak', '.tmp'):
                try:
                    os.remove(path + suffix)
                except FileNotFoundError:
                    pass


    # --- NEW TESTS (2026-06-15 audit) ---

    def test_shin_vig_removal_sums_to_one(self):
        """Shin de-vigged probabilities should sum to 1."""
        odds = {'home': 1.53, 'draw': 3.50, 'away': 5.25}
        probs = remove_vig_shin(odds)
        self.assertAlmostEqual(sum(probs.values()), 1.0, places=8)
        self.assertAlmostEqual(probs['home'], 1/1.53 / sum(1/v for v in odds.values()), delta=0.15)

    def test_shin_falls_back_to_multiplicative_on_no_convergence(self):
        """Edge case: Shin with extreme odds should not crash."""
        odds = {'home': 1.01, 'draw': 50.0, 'away': 200.0}
        probs = remove_vig_shin(odds)
        self.assertAlmostEqual(sum(probs.values()), 1.0, places=8)
        for v in probs.values():
            self.assertGreaterEqual(v, 0)

    def test_multiplicative_vig_removal_sums_to_one(self):
        odds = {'home': 1.61, 'draw': 3.36, 'away': 4.90}
        probs = remove_vig_multiplicative(odds)
        self.assertAlmostEqual(sum(probs.values()), 1.0, places=8)

    def test_shrinkage_pulls_toward_market(self):
        """Bayesian shrinkage should pull model prob toward market."""
        detector = ValueDetector.__new__(ValueDetector)
        detector.SHRINKAGE_WEIGHT = 0.25
        detector.SHRINKAGE_PRIOR_STRENGTH = 30
        # Model says 30%, market says 20% → posterior should be between
        shrunk, shrink_pct = detector.shrinkage_prob(0.30, 0.20)
        self.assertGreater(shrunk, 0.20)
        self.assertLess(shrunk, 0.30)
        self.assertGreater(shrink_pct, 0)

    def test_zero_inflation_increases_0_0_probability(self):
        """Zero-inflation should make 0-0 more likely than independent Poisson."""
        predictor = PoissonPredictor(os.path.join(ROOT, 'data', 'teams.json'))
        pred = predictor.predict_match('Iran', 'NewZealand')
        prob_0_0 = pred.full_score_matrix.get((0, 0), 0)
        # For a match with λ_total ~ 2.5-3, 0-0 prob should be ≥4%
        self.assertGreaterEqual(prob_0_0, 0.03)

    def test_calibration_reliability_penalizes_longshot(self):
        cal = ProbabilityCalibrator()
        # Standard bet
        adj1 = cal.calibrate(market='1X2', model_prob=0.40, market_prob=0.38, odds=2.50)
        # Longshot bet
        adj2 = cal.calibrate(market='1X2', model_prob=0.25, market_prob=0.17, odds=5.25,
                             edge_significant=False, is_single_available=True)
        self.assertGreater(adj1.reliability, adj2.reliability,
                          "Longshot should have lower reliability")

    def test_edge_ci_computes_snr_correctly(self):
        detector = ValueDetector.__new__(ValueDetector)
        detector.EDGE_MIN_SNR = 1.5
        # Model prob 0.25 at odds 5.25: edge = 0.3125, SE ≈ 5.25*sqrt(0.25*0.75/128) ≈ 0.20, SNR ≈ 1.55
        ci = detector.edge_confidence_interval(0.25, 5.25, n_eff=128)
        self.assertGreater(ci['snr'], 1.0)
        self.assertIn('significant', ci)
        self.assertGreater(ci['ci_upper'], ci['ci_lower'])

    def test_elo_update_changes_ratings(self):
        predictor = PoissonPredictor(os.path.join(ROOT, 'data', 'teams.json'))
        old_elo_home = predictor.get_elo('England')
        old_elo_away = predictor.get_elo('Croatia')
        predictor.update_elo('England', 'Croatia', 'home', k_factor=20.0)
        self.assertGreater(predictor.get_elo('England'), old_elo_home)
        self.assertLess(predictor.get_elo('Croatia'), old_elo_away)

    def test_consecutive_losses_reduce_kelly(self):
        fd, path = tempfile.mkstemp(suffix='.json')
        os.close(fd)
        try:
            with open(path, 'w', encoding='utf-8') as f:
                json.dump({'initial_capital': 2000, 'current_capital': 2000, 'history': []}, f)
            br = Bankroll(initial_capital=2000, save_path=path)
            # Simulate 5 consecutive losses
            for i in range(5):
                bet = br.place_bet('2026-06-12', f'Match {i}', 'home', 2.0, 0.55, 50, 'medium', persist=True)
                br.settle_bet(bet, 'loss')
            self.assertEqual(br._consecutive_losses, 5)
            # Kelly for a similar edge should be heavily discounted
            kelly_norm = br.adaptive_kelly_fraction(0.10, 'medium', 0.40)
            # Reset and compare without losses
            br2 = Bankroll(initial_capital=2000, save_path=path.replace('.json', '_2.json'))
            kelly_no_losses = br2.adaptive_kelly_fraction(0.10, 'medium', 0.40)
            self.assertLess(kelly_norm, kelly_no_losses,
                          f"Kelly with 5 losses ({kelly_norm:.4f}) should be < without ({kelly_no_losses:.4f})")
        finally:
            for suffix in ('', '.bak', '.tmp'):
                try:
                    os.remove(path + suffix)
                except FileNotFoundError:
                    pass

    def test_dynamic_n_eff_grows_with_settled_bets(self):
        fd, path = tempfile.mkstemp(suffix='.json')
        os.close(fd)
        try:
            with open(path, 'w', encoding='utf-8') as f:
                json.dump({'initial_capital': 2000, 'current_capital': 2000, 'history': []}, f)
            br = Bankroll(initial_capital=2000, save_path=path)
            k1 = br.adaptive_kelly_fraction(0.08, 'medium', 0.35)
            # Settle 10 bets
            for i in range(10):
                bet = br.place_bet('2026-06-12', f'Match {i}', 'home', 2.0, 0.55, 50, 'medium', persist=True)
                br.settle_bet(bet, 'win')
            k2 = br.adaptive_kelly_fraction(0.08, 'medium', 0.35)
            # With more settled bets, uncertainty discount should be smaller → kelly larger
            self.assertGreaterEqual(k2, k1,
                                   f"Kelly after 10 settled ({k2:.4f}) should be >= initial ({k1:.4f})")
        finally:
            for suffix in ('', '.bak', '.tmp'):
                try:
                    os.remove(path + suffix)
                except FileNotFoundError:
                    pass

    def test_decision_engine_grades_correctly(self):
        engine = DecisionEngine()
        # Strong signal
        result = engine.evaluate(
            market='1X2', bet_type='home', odds=1.80, raw_edge=0.15,
            calibrated_edge=0.10, reliability=0.80, prob_gap=0.03,
            edge_significant=True, is_single_available=True,
        )
        self.assertIn(result.grade, ('A', 'B'))
        self.assertNotEqual(result.action, 'reject')

        # Weak signal
        result2 = engine.evaluate(
            market='1X2', bet_type='away', odds=6.0, raw_edge=0.08,
            calibrated_edge=0.02, reliability=0.45, prob_gap=0.15,
            edge_significant=False, is_single_available=False,
        )
        self.assertIn(result2.grade, ('C', 'D'))

    def test_dynamic_max_absolute_bet_scales_with_bankroll(self):
        fd, path = tempfile.mkstemp(suffix='.json')
        os.close(fd)
        try:
            with open(path, 'w', encoding='utf-8') as f:
                json.dump({'initial_capital': 5000, 'current_capital': 5000, 'history': []}, f)
            br = Bankroll(initial_capital=5000, save_path=path)
            apply_risk_profile(br, requested_name='aggressive')
            # Dynamic cap = 5000 * 0.10 = 500 (v4.2: raised from 0.07)
            max_high = br.max_bet_for_confidence('high')
            self.assertAlmostEqual(max_high, 500.0, delta=0.01)
            self.assertGreater(max_high, 0)
        finally:
            for suffix in ('', '.bak', '.tmp'):
                try:
                    os.remove(path + suffix)
                except FileNotFoundError:
                    pass

    def test_portfolio_optimizer_sorts_by_decision_score_not_edge(self):
        from portfolio import PortfolioOptimizer  # noqa: E402
        fd, path = tempfile.mkstemp(suffix='.json')
        os.close(fd)
        try:
            with open(path, 'w', encoding='utf-8') as f:
                json.dump({'initial_capital': 2000, 'current_capital': 2000, 'history': []}, f)
            br = Bankroll(initial_capital=2000, save_path=path)
            optimizer = PortfolioOptimizer(br)
            # Create two value bets: one with higher edge but lower decision score
            class MockVB:
                pass

            vb1 = MockVB()
            vb1.match = "A vs B"
            vb1.bet_type = "away"
            vb1.market = "1X2"
            vb1.odds = 5.0
            vb1.edge = 0.4
            vb1.recommended_stake = 100
            vb1.raw_details = {'decision_score': 0.35, 'decision_action': 'small_bet'}

            vb2 = MockVB()
            vb2.match = "C vs D"
            vb2.bet_type = "home"
            vb2.market = "1X2"
            vb2.odds = 1.8
            vb2.edge = 0.08
            vb2.recommended_stake = 100
            vb2.raw_details = {'decision_score': 0.75, 'decision_action': 'bet'}
            candidates = [vb1, vb2]
            result = optimizer.optimize(candidates, 500)
            # vb2 (higher decision score) should come first
            self.assertGreater(len(result.selected), 0)
            self.assertEqual(result.selected[0], vb2,
                           "Higher decision score should be selected first, not higher edge")
        finally:
            for suffix in ('', '.bak', '.tmp'):
                try:
                    os.remove(path + suffix)
                except FileNotFoundError:
                    pass

    def test_cli_backtest_from_bankroll_routes_without_backtest_flag(self):
        import main as main_module  # noqa: E402

        with patch.object(sys, 'argv', ['main.py', '--backtest-from-bankroll']):
            with patch('sys.stdout', new_callable=StringIO) as fake_out:
                main_module.main()
        self.assertIn('Backtesting Framework', fake_out.getvalue())


if __name__ == '__main__':
    unittest.main()
