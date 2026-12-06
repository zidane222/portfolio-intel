"""Offline tests for recon_sink (KAN-55). No network.
Run: python3 -m unittest scripts/test_recon_sink.py"""
import io
import os
import sys
import unittest
from contextlib import redirect_stdout
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import recon_sink as s  # noqa: E402

HOUSE = {'run_id': 'r1', 'run_at': '2026-12-06T07:00:00Z', 'chamber': 'house', 'source_label': 'official',
         'match_rate': 0.9, 'matched': 90, 'only_official': 5, 'only_fmp': 5, 'filing_completeness': 0.86,
         'target': 0.95, 'status': 'ok', 'error': None}


class Rules(unittest.TestCase):
    def test_house_under_target_alerts(self):
        self.assertTrue(s.should_alert(HOUSE))

    def test_house_at_target_no_alert(self):
        self.assertFalse(s.should_alert({**HOUSE, 'match_rate': 0.96}))

    def test_house_failed_alerts(self):
        self.assertTrue(s.should_alert({**HOUSE, 'match_rate': 1.0, 'status': 'failed'}))

    def test_senate_never_alerts_on_target(self):
        self.assertFalse(s.should_alert({**HOUSE, 'chamber': 'senate', 'match_rate': 0.1}))

    def test_queue_keeps_public_fields_only(self):
        rows = s.queue_rows([{'key': 'k', 'side': 'fmp', 'cause': 'amount_band',
                              'raw_diff': {'ticker': 'X', 'secret': 'no', 'fmp': {'amount': '$1', 'url': 'no'}}}], 'r1')
        self.assertEqual(rows[0]['raw_diff'], {'ticker': 'X', 'fmp': {'amount': '$1'}})


class Gating(unittest.TestCase):
    def test_off_is_noop(self):
        with mock.patch.dict(os.environ, {'RECON_V2': ''}), mock.patch.object(s, '_supabase') as sb:
            self.assertFalse(s.write_run(HOUSE))
            self.assertFalse(s.queue_mismatches([{'key': 'k', 'side': 'fmp'}], 'r1'))
            self.assertFalse(s.alert(HOUSE))
            sb.assert_not_called()

    def test_fail_soft_logs_class_only(self):
        boom = mock.Mock(side_effect=RuntimeError('https://x.supabase.co key=abc'))
        with mock.patch.dict(os.environ, {'RECON_V2': 'true'}), mock.patch.object(s, '_supabase', boom), \
                mock.patch.object(s, '_bq_append'):
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertFalse(s.write_run(HOUSE))
        self.assertIn('RuntimeError', out.getvalue())
        self.assertNotIn('supabase.co', out.getvalue())


if __name__ == '__main__':
    unittest.main()
