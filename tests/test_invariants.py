import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
SRC = os.path.join(ROOT, 'src')
sys.path.insert(0, SRC)

from bankroll import Bankroll  # noqa: E402
from predictor import PoissonPredictor  # noqa: E402
from result_store import (  # noqa: E402
    SOURCE_PRIORITY,
    add_manual_result,
    fetch_live_results_with_fallback,
    fetch_result_records_with_fallback,
)
from unified_api import UnifiedAPI  # noqa: E402


class InvariantTests(unittest.TestCase):
    def test_raw_1x2_matches_full_score_matrix(self):
        predictor = PoissonPredictor(os.path.join(ROOT, 'data', 'teams.json'))
        pred = predictor.predict_match('England', 'Croatia')
        raw_home = sum(p for (h, a), p in pred.full_score_matrix.items() if h > a)
        raw_draw = sum(p for (h, a), p in pred.full_score_matrix.items() if h == a)
        raw_away = sum(p for (h, a), p in pred.full_score_matrix.items() if h < a)
        self.assertAlmostEqual(pred.raw_prob_home, raw_home, places=8)
        self.assertAlmostEqual(pred.raw_prob_draw, raw_draw, places=8)
        self.assertAlmostEqual(pred.raw_prob_away, raw_away, places=8)
        self.assertAlmostEqual(pred.raw_prob_home + pred.raw_prob_draw + pred.raw_prob_away, 1.0, places=8)

    def test_exec_probs_are_explicitly_separate_from_raw_probs(self):
        predictor = PoissonPredictor(os.path.join(ROOT, 'data', 'teams.json'))
        pred = predictor.predict_match('England', 'Croatia')
        self.assertNotAlmostEqual(pred.raw_prob_home, pred.exec_prob_home, places=6)
        self.assertNotAlmostEqual(pred.raw_expected_score, pred.exec_expected_score, places=6)
        self.assertAlmostEqual(pred.exec_prob_home + pred.exec_prob_draw + pred.exec_prob_away, 1.0, places=8)

    def test_recommended_stake_and_place_bet_share_same_cap_contract(self):
        fd, path = tempfile.mkstemp(suffix='.json')
        os.close(fd)
        try:
            with open(path, 'w', encoding='utf-8') as f:
                json.dump({'initial_capital': 5000, 'current_capital': 5000, 'history': []}, f)
            bankroll = Bankroll(initial_capital=5000, save_path=path)
            stake, _, meta = bankroll.recommended_stake(0.55, 2.1, 'high', bet_date='2026-06-18')
            self.assertLessEqual(stake, meta['effective_max'] + 1e-6)
            bankroll.place_bet(
                date='2026-06-18',
                match='England vs Croatia',
                bet_type='home',
                odds=2.1,
                model_prob=0.55,
                stake=min(stake or 10.0, meta['effective_max']),
                confidence='high',
                persist=True,
            )
        finally:
            for suffix in ('', '.bak', '.tmp'):
                try:
                    os.remove(path + suffix)
                except FileNotFoundError:
                    pass

    def test_live_external_bet_must_pass_same_exposure_checks(self):
        fd, path = tempfile.mkstemp(suffix='.json')
        os.close(fd)
        try:
            with open(path, 'w', encoding='utf-8') as f:
                json.dump({'initial_capital': 1000, 'current_capital': 1000, 'history': []}, f)
            bankroll = Bankroll(initial_capital=1000, save_path=path)
            with self.assertRaises(ValueError):
                bankroll.record_live_external_bet(
                    date='2026-06-18',
                    match='England vs Croatia',
                    bet_type='away',
                    odds=5.25,
                    model_prob=0.25,
                    stake=999.0,
                    confidence='low',
                    reason='already printed elsewhere',
                )
        finally:
            for suffix in ('', '.bak', '.tmp'):
                try:
                    os.remove(path + suffix)
                except FileNotFoundError:
                    pass

    def test_historical_import_is_marked_and_quarantined_from_live_risk(self):
        fd, path = tempfile.mkstemp(suffix='.json')
        os.close(fd)
        try:
            with open(path, 'w', encoding='utf-8') as f:
                json.dump({'initial_capital': 1000, 'current_capital': 1000, 'history': []}, f)
            bankroll = Bankroll(initial_capital=1000, save_path=path)
            bet = bankroll.record_historical_import(
                date='2026-06-14',
                match='Netherlands T2 x IvoryCoast +1',
                bet_type='parlay_2x1',
                odds=4.63,
                model_prob=0.117,
                stake=25,
                confidence='low',
                market='parlay',
                reason='phase2 test import',
            )
            self.assertTrue(bet.imported)
            self.assertEqual(bet.source_type, 'historical_import')
            self.assertEqual(bet.import_reason, 'phase2 test import')
        finally:
            for suffix in ('', '.bak', '.tmp'):
                try:
                    os.remove(path + suffix)
                except FileNotFoundError:
                    pass

    def test_result_store_returns_same_match_set_for_cli_and_unified_api(self):
        records = fetch_result_records_with_fallback()
        live_results = fetch_live_results_with_fallback()
        unified = UnifiedAPI().fetch_results_with_fallback()
        self.assertEqual({r.match_key for r in records}, {r.match_name for r in live_results})
        self.assertEqual({r.match_key for r in records}, {row['match_key'] for row in unified})

    def test_result_store_source_priority_is_stable(self):
        records = fetch_result_records_with_fallback()
        for record in records:
            self.assertEqual(record.source_priority, SOURCE_PRIORITY[record.source])

    def test_known_results_only_fill_missing_api_results(self):
        records = fetch_result_records_with_fallback()
        seen = {}
        for record in records:
            if record.match_key in seen:
                self.fail(f"duplicate result record for {record.match_key}")
            seen[record.match_key] = record.source

    def test_manual_cache_schema_version_written(self):
        fd, path = tempfile.mkstemp(suffix='.json')
        os.close(fd)
        try:
            add_manual_result('England', 'Croatia', 1, 0, '2026-06-18', -1, path)
            with open(path, 'r', encoding='utf-8') as f:
                payload = json.load(f)
            self.assertEqual(payload.get('schema_version'), 'v2')
            self.assertIn('generated_by', payload)
        finally:
            try:
                os.remove(path)
            except FileNotFoundError:
                pass


if __name__ == '__main__':
    unittest.main()
