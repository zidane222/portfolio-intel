"""Offline tests for scripts/recon.py. Run: python3 -m unittest scripts/test_recon.py"""
import json, os, sys, tempfile, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import recon as r  # noqa: E402


class Norm(unittest.TestCase):
    def test_member(self):
        self.assertEqual(r.norm_member('Hon.. Sessions, Pete'), 'sessions_p')
        self.assertEqual(r.norm_member(last='Sessions', first='Peter'), 'sessions_p')
        self.assertEqual(r.norm_member('Bill Keating'), 'keating_w')
        self.assertEqual(r.norm_member('Salazar, María Elvira'), 'salazar_m')

    def test_ticker_type_band_date(self):
        self.assertEqual(r.norm_ticker('BRK-B'), r.norm_ticker('BRK/B'))
        self.assertEqual(r.norm_ticker('NASDAQ:AAPL'), 'AAPL')
        self.assertEqual(r.norm_ticker('--'), '')
        self.assertEqual(r.ticker_slot('', 'Apple Inc. Common Stock'), 'name:apple')
        self.assertEqual(r.norm_type('Sale (Partial)'), 'S')
        self.assertEqual(r.norm_type('gift'), '')
        self.assertEqual(r.amount_band('$1,001 - $15,000'), '1K-15K')
        self.assertEqual(r.amount_band('SP $15,001 -'), '15K-50K')
        self.assertEqual(r.amount_band('$50,000,001 +'), '50M+')
        self.assertEqual(r.amount_band('Spouse/DC Over $1,000,000'), '')
        self.assertEqual(r.norm_date('10/1/26'), '2026-10-01')
        self.assertEqual(r.norm_date('2026-10-20T00:00:00', '2026-10-10'), '')


def fmp(last, first, sym, date, typ, amt, disc):
    return {'lastName': last, 'firstName': first, 'symbol': sym, 'assetDescription': sym or 'Acme Widgets Inc',
            'transactionDate': date, 'type': typ, 'amount': amt, 'disclosureDate': disc}


def ours(name, sym, date, typ, amt, filed, desc='x', **kw):
    return {'representative': name, 'ticker': sym, 'description': desc, 'date': date, 'type': typ, 'amount': amt,
            'filed': filed, 'source': 'house', **kw}


class Reconcile(unittest.TestCase):
    def test_counts_scope_and_dup_pairing(self):
        d = {'trades': [
            ours('Fields, Cleo', 'NVDA', '2026-10-01', 'Purchase', '$1,001 - $15,000', '2026-10-14'),
            ours('Taylor, Jim', '', '2026-10-15', 'Sale', '$1,001 - $15,000', '2026-10-15', desc='Acme Widgets Inc'),
            ours('Old, Ann', 'X', '2026-09-01', 'Purchase', '$1,001 - $15,000', '2026-09-02'),
        ]}
        f = [fmp('Fields', 'Cleo', 'NVDA', '2026-10-01', 'Purchase', '$1,001 - $15,000', '2026-10-16'),
             fmp('Fields', 'Cleo', 'NVDA', '2026-10-01', 'Purchase', '$1,001 - $15,000', '2026-10-16'),
             fmp('Taylor', 'James', '', '2026-10-15', 'Sale (Partial)', '$1,001 - $15,000', '2026-10-16'),
             fmp('Late', 'Bo', 'AAPL', '2026-11-01', 'Purchase', '$1,001 - $15,000', '2026-11-06')]
        res, mm = r.reconcile_house(d, f, '2026-11-07')
        self.assertEqual((res['matched'], res['only_official'], res['only_fmp']), (2, 0, 1))
        self.assertEqual(res['period'], ['2026-10-16', '2026-11-05'])
        self.assertEqual(res['status'], 'below_target')
        self.assertTrue(any(m['side'] == 'both' and 'partial' in m['raw_diff'] for m in mm))

    def test_cli_output_shape_from_cache(self):
        with tempfile.TemporaryDirectory() as t:
            today = '2026-11-07'
            json.dump([fmp('A', 'B', 'X', '2026-10-01', 'P', '$1,001 - $15,000', '2026-10-16')],
                      open(os.path.join(t, f'house-latest_{today}.json'), 'w'))
            json.dump([{}, {}], open(os.path.join(t, f'senate-latest_{today}.json'), 'w'))
            json.dump({'trades': []}, open(os.path.join(t, 'trades.json'), 'w'))
            out = os.path.join(t, 'o.json')
            os.environ.pop('FMP_API_KEY', None)
            r.main(['--trades', os.path.join(t, 'trades.json'), '--fmp-cache', t, '--out', out, '--run-date', today])
            rep = json.load(open(out))
            self.assertEqual([x['chamber'] for x in rep['runs']], ['house', 'senate'])
            s = rep['runs'][1]
            self.assertEqual((s['source_label'], s['only_fmp'], s['target']), ('fmp_fill', 2, None))
            need = {"run_id", "run_at", "chamber", "source_label", "match_rate", "matched", "only_official", "only_fmp",
                    "filing_completeness", "target", "status", "error"}
            self.assertTrue(all(need <= set(x) for x in rep['runs']))
            self.assertTrue(all(set(m) == {'key', 'side', 'raw_diff', 'cause'} for m in rep['mismatches']))


if __name__ == '__main__':
    unittest.main()
