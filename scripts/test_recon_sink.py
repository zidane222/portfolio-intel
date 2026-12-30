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

    def test_house_error_status_alerts_and_stores_failed(self):
        r = {**HOUSE, 'match_rate': 1.0, 'status': 'error'}
        self.assertTrue(s.should_alert(r))
        self.assertEqual(s.run_row(r)['status'], 'failed')
        self.assertTrue(s.alert_text(r)[0].startswith('House reconciliation run failed'))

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


# ── KAN-55 qa: flag off means old behavior ─────────────────────────────────
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class FlagOff(unittest.TestCase):
    def test_sink_cli_noop_when_unset_or_false(self):
        for v in (None, '', 'false', 'False', '0', 'yes'):
            env = {k: x for k, x in os.environ.items() if k != 'RECON_V2'}
            if v is not None:
                env['RECON_V2'] = v
            with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(s, '_supabase') as sb, \
                    mock.patch.object(s, '_bq_append') as bq, mock.patch('urllib.request.urlopen') as post:
                out = io.StringIO()
                with redirect_stdout(out):
                    self.assertEqual(s.main(['--in', '/nonexistent.json']), 0)
                self.assertIn('recon_v2 is off', out.getvalue(), v)
                sb.assert_not_called(); bq.assert_not_called(); post.assert_not_called()

    def test_history_load_defaults_unchanged(self):
        import importlib
        env = {k: x for k, x in os.environ.items() if k != 'KEEP_YEARS'}
        with mock.patch.dict(os.environ, env, clear=True):
            import history_load as hl
            hl = importlib.reload(hl)
            self.assertEqual(hl.KEEP_YEARS, 5)
            for bad in ('', '0', '-3', 'x', None):
                self.assertEqual(hl._keep_years(bad), 5)
            self.assertEqual(hl._keep_years('7'), 7)

    def test_history_load_old_args_path_unchanged(self):
        import history_load as hl
        calls = []
        stubs = {n: mock.Mock(side_effect=lambda *a, n=n: calls.append(n)) for n in
                 ('to_supabase', 'to_bigquery', 'to_bigquery_news', 'to_bigquery_flags')}
        with mock.patch.dict(os.environ, {'RECON_V2': ''}), mock.patch.object(hl, 'load_trades', return_value=[]), \
                mock.patch.object(hl, 'load_prices', return_value=[]), mock.patch.object(hl, 'recon_corrections') as rc, \
                mock.patch.object(sys, 'argv', ['history_load.py', '--trades', 'trades.json', '--prices', 'recent']), \
                mock.patch.multiple(hl, **stubs), redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as e:
                hl.main()
        self.assertEqual(e.exception.code, 0)
        self.assertEqual(calls, ['to_supabase', 'to_bigquery', 'to_bigquery_news', 'to_bigquery_flags'])
        rc.assert_not_called()
        self.assertEqual(hl.KEEP_YEARS, 5)

    def test_history_corrections_noop_when_off(self):
        import history_load as hl
        with mock.patch.dict(os.environ, {'RECON_V2': 'false'}), mock.patch.object(hl, 'load_corrections') as lc, \
                redirect_stdout(io.StringIO()):
            self.assertEqual(hl.recon_corrections('/nonexistent.json'), 0)
        lc.assert_not_called()

    def test_fetch_trades_recon_steps_gated(self):
        import yaml
        wf = yaml.safe_load(open(os.path.join(ROOT, '.github/workflows/fetch_trades.yml')))
        steps = wf['jobs']['fetch']['steps']
        recon = [x for x in steps if 'recon.py' in x.get('run', '')]
        self.assertEqual(len(recon), 1)
        self.assertEqual(recon[0]['if'], "steps.flags.outputs.recon_v2 == 'true'")
        self.assertTrue(recon[0].get('continue-on-error'))
        hist = next(x for x in steps if 'history_load.py --trades' in x.get('run', ''))
        body = hist['run']
        gate = body.index('if [ "$RECON_V2" = true ]; then')
        for cmd in ('recon_sink.py', '--recon-corrections'):
            self.assertGreater(body.index(cmd), gate, cmd)
        self.assertLess(body.index('history_load.py --trades trades.json --prices recent'), gate)
        self.assertNotIn('--keep-years', body)
        for x in steps:
            if 'RECON_V2' in (x.get('env') or {}):
                self.assertEqual(x['env']['RECON_V2'], '${{ steps.flags.outputs.recon_v2 }}')


if __name__ == '__main__':
    unittest.main()
