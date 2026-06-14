import json
import os
import sys
import tempfile
import unittest
from datetime import date

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
SRC = os.path.join(ROOT, 'src')
sys.path.insert(0, SRC)

from bankroll import Bankroll
from analyzer import ValueDetector
from live_api import parse_live_payload
from predictor import PoissonPredictor
from risk_profiles import apply_risk_profile, resolve_profile, DEFAULT_PROFILE_NAME
from order_review import review_pending_orders
from live_api import LiveMatch
from backtest import load_bankroll_replay_report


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
            bankroll.place_bet('2026-06-18', 'Future Match', 'away', 5.0, 0.25, 200, 'low', persist=True)

            stats = bankroll.stats()
            self.assertEqual(stats.pending_stake, 250)
            self.assertAlmostEqual(stats.available_for_daily, bankroll.daily_exposure_limit() - 50)
        finally:
            for suffix in ('', '.bak', '.tmp'):
                try:
                    os.remove(path + suffix)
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

            bets = detector.analyze_match({
                'date': '2026-06-12',
                'home': 'Canada',
                'away': 'BosniaHerzegovina',
                'odds': {'home': 1.61, 'draw': 3.36, 'away': 4.90},
            })
            away = next(b for b in bets if b.bet_type == 'away')

            self.assertNotEqual(away.confidence, 'high')
            self.assertIn('cap confidence', away.analysis)
            self.assertLessEqual(away.raw_details['risk_multiplier'], detector.LONGSHOT_STAKE_MULT)

            # The edge may still be positive; the fix is to keep it visible
            # while forcing longshot calibration risk into sizing/display.
            self.assertGreater(away.edge, 0)
            self.assertGreaterEqual(away.recommended_stake, bankroll.MIN_BET)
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
            self.assertEqual(saved.strategy_version, 'v4')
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

            match = {
                'date': '2026-06-13',
                'home': 'Australia',
                'away': 'Turkiye',
                'odds': {'home': 5.15, 'draw': 3.40, 'away': 1.65},
                'single_spf': True,
                'single_rqspf': False,
            }
            bets = detector.analyze_match(match)
            self.assertTrue(bets)
            # daily_picks_from_matches should portfolio-filter rather than keep all same-match variants
            from analyzer import PickGenerator
            gen = PickGenerator(detector, bankroll)
            result = gen.daily_picks_from_matches('2026-06-13', [match])
            selected = result['picks']
            self.assertLessEqual(len(selected), 1)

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


if __name__ == '__main__':
    unittest.main()
