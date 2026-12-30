"""Offline tests for scripts/recon.py. Run: python3 -m unittest scripts/test_recon.py"""
import io, json, os, subprocess, sys, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock
HERE = os.path.dirname(os.path.abspath(__file__))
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


# ── KAN-55 qa: normalization edge cases (method doc section 2) ─────────────
class NormEdges(unittest.TestCase):
    def test_member_titles_suffixes_order_and_nicknames(self):
        self.assertEqual(r.norm_member('Rep. Beyer, Donald Sternoff Jr.'), 'beyer_d')
        self.assertEqual(r.norm_member('Hon. Nancy Pelosi'), 'pelosi_n')
        self.assertEqual(r.norm_member('Dr. Mike Simpson III'), 'simpson_m')
        self.assertEqual(r.norm_member('McClain Delaney, April'), 'mcclain-delaney_a')
        self.assertNotEqual(r.norm_member('Salazar, Maria'), r.norm_member('Salazar-X, Maria'))
        for nick, full in (('Bob', 'Robert'), ('Dick', 'Richard'), ('Jim', 'James'), ('Chuck', 'Charles'),
                           ('Ted', 'Edward'), ('Mike', 'Michael'), ('Pete', 'Peter'), ('Bill', 'William')):
            self.assertEqual(r.norm_member(f'Smith, {nick}'), r.norm_member(last='Smith', first=full))
        self.assertEqual(r.norm_member(''), '')

    def test_ticker_edges(self):
        self.assertEqual(r.norm_ticker(' nyse:ko '), 'KO')
        self.assertEqual(r.norm_ticker('NYSEARCA:SPY'), 'SPY')
        self.assertEqual(r.norm_ticker('AAPL.US'), 'AAPL')
        self.assertEqual(r.norm_ticker('AAPL:US'), 'AAPL')
        self.assertEqual(r.norm_ticker('BRK B'), r.norm_ticker('BRK-B'))
        self.assertEqual(r.norm_ticker('GOOG'), r.norm_ticker('GOOGL'))
        self.assertEqual(r.norm_ticker('BRK.A'), r.norm_ticker('BRK.B'))
        for blank in ('', None, '--', 'N/A', 'ST', 'SP'):
            self.assertEqual(r.norm_ticker(blank), '', blank)
        self.assertEqual(r.norm_ticker('K0', ocr=True), 'KO')
        self.assertNotEqual(r.norm_ticker('K0', ocr=False), 'KO')

    def test_date_edges(self):
        self.assertEqual(r.norm_date('10/01/2026'), '2026-10-01')
        self.assertEqual(r.norm_date('2026-10-01T00:00:00.000Z'), '2026-10-01')
        self.assertEqual(r.norm_date('1-5-26'), '2026-01-05')
        self.assertEqual(r.norm_date('1.5.26'), '2026-01-05')
        self.assertEqual(r.norm_date('13/45/2026'), '')
        self.assertEqual(r.norm_date('garbage'), '')
        self.assertEqual(r.norm_date('2026-10-10', '2026-10-10'), '2026-10-10')
        self.assertEqual(r.norm_date('10/11/2026', '2026-10-10'), '')

    def test_type_edges(self):
        for v in ('P', 'purchase', ' Purchase '):
            self.assertEqual(r.norm_type(v), 'P')
        for v in ('S', 'Sale', 'Sale (Full)', 'S (partial)', 'Partial Sale', 'sale  (partial)'):
            self.assertEqual(r.norm_type(v), 'S', v)
        for v in ('E', 'Exchange'):
            self.assertEqual(r.norm_type(v), 'E')
        for v in ('', None, 'Gift', 'Received'):
            self.assertEqual(r.norm_type(v), '')
        self.assertTrue(r.is_partial('S (partial)'))
        self.assertFalse(r.is_partial('Sale (Full)'))

    def test_band_edges(self):
        cases = {'$15,001 - $50,000': '15K-50K', '$50,001-$100,000': '50K-100K', '$100,001 - $250,000': '100K-250K',
                 '$250,001 - $500,000': '250K-500K', '$500,001 - $1,000,000': '500K-1M',
                 '$1,000,001 - $5,000,000': '1M-5M', '$5,000,001 - $25,000,000': '5M-25M',
                 '$25,000,001 - $50,000,000': '25M-50M', 'Over $50,000,000': '50M+', '$50,000,001 - ': '50M+',
                 '>$50M': '50M+', 'NVIDIA (NVDA) [ST] JT $1,001 - $15,000': '1K-15K',
                 'Spouse/DC Over $1,000,000 $1,000,001 - $5,000,000': '1M-5M', '$15,000': '15K-50K',
                 '': '', 'none': '', 'Spouse/DC Over $1,000,000': ''}
        for text, band in cases.items():
            self.assertEqual(r.amount_band(text), band, text)


# ── KAN-55 qa: matching ─────────────────────────────────────────────────────
class Matching(unittest.TestCase):
    RUN = '2026-11-07'
    AMT = '$1,001 - $15,000'

    def rec(self, ours_rows, fmp_rows_, extra=None):
        return r.reconcile_house({'trades': ours_rows, **(extra or {})}, fmp_rows_, self.RUN)

    def test_duplicates_pair_by_count(self):
        o = [ours('Fields, Cleo', 'NVDA', '2026-10-01', 'P', self.AMT, '2026-10-16')] * 2
        f = [fmp('Fields', 'Cleo', 'NVDA', '2026-10-01', 'Purchase', self.AMT, '2026-10-16')]
        res, _ = self.rec(o, f)
        self.assertEqual((res['matched'], res['only_official'], res['only_fmp']), (1, 1, 0))
        res, _ = self.rec(o[:1], f * 2)
        self.assertEqual((res['matched'], res['only_official'], res['only_fmp']), (1, 0, 1))

    def test_asset_name_key_when_no_ticker(self):
        o = [ours('Wagner, Ann', '', '2026-10-15', 'S', self.AMT, '2026-10-20', desc='Acme Widgets Inc Common Stock')]
        f = [fmp('Wagner', 'Ann', '--', '2026-10-15', 'Sale', self.AMT, '2026-10-20')]
        f[0]['assetDescription'] = 'ACME WIDGETS INC'
        res, _ = self.rec(o, f)
        self.assertEqual(res['matched'], 1)
        f[0]['assetDescription'] = 'Other Holdings LLC'
        res, mm = self.rec(o, f)
        self.assertEqual(res['matched'], 0)

    def test_one_scope_date_and_two_day_lag(self):
        f = [fmp('A', 'Bo', 'X', '2026-10-01', 'P', self.AMT, '2026-10-16'),   # window start
             fmp('C', 'Di', 'Y', '2026-11-01', 'P', self.AMT, '2026-11-05'),   # last in-scope day
             fmp('E', 'Fa', 'Z', '2026-11-02', 'P', self.AMT, '2026-11-06')]   # inside the 2-day lag
        # Our signature date is before the window; FMP posting date puts the filing in scope on both sides.
        o = [ours('A, Bo', 'X', '2026-10-01', 'P', self.AMT, '2026-10-14'),
             ours('C, Di', 'Y', '2026-11-01', 'P', self.AMT, '2026-11-05'),
             ours('E, Fa', 'Z', '2026-11-02', 'P', self.AMT, '2026-11-06')]
        res, _ = self.rec(o, f)
        self.assertEqual(res['period'], ['2026-10-16', '2026-11-05'])
        self.assertEqual((res['in_scope_official'], res['in_scope_fmp']), (2, 2))
        self.assertEqual((res['matched'], res['only_official'], res['only_fmp']), (2, 0, 0))
        self.assertEqual(res['match_rate'], 1.0)
        self.assertEqual(res['status'], 'ok')

    def test_partial_sale_counts_as_sale_with_raw_diff_logged(self):
        o = [ours('Sessions, Pete', 'SBUX', '2026-10-02', 'S (partial)', self.AMT, '2026-10-16', owner='SP')]
        f = [fmp('Sessions', 'Peter', 'SBUX', '2026-10-02', 'Sale', '$1,001 - $15,000', '2026-10-16')]
        res, mm = self.rec(o, f)
        self.assertEqual(res['matched'], 1)
        logs = [m for m in mm if m['side'] == 'both']
        self.assertEqual(len(logs), 1)
        self.assertEqual(logs[0]['raw_diff']['partial'], [True, False])
        self.assertEqual(logs[0]['raw_diff']['owner'], ['SP', ''])
        self.assertEqual(logs[0]['cause'], 'matched_raw_difference')

    def test_logged_differences_never_change_match(self):
        o = [ours('Fields, Cleo', 'NVDA', '2026-10-01', 'P', 'JT $1,001 - $15,000', '2026-10-14', desc='NVIDIA Corp', owner='JT')]
        f = [fmp('Fields', 'Cleo', 'NVDA', '2026-10-01', 'Purchase', '$1,001 - $15,000', '2026-10-16')]
        res, mm = self.rec(o, f)
        self.assertEqual(res['matched'], 1)
        self.assertEqual(set(mm[0]['raw_diff']), {'owner', 'filed', 'asset', 'amount'})

    def test_field_differences_do_not_match(self):
        base = ('Fields, Cleo', 'NVDA', '2026-10-01', 'P', self.AMT, '2026-10-16')
        f = [fmp('Fields', 'Cleo', 'NVDA', '2026-10-01', 'Purchase', self.AMT, '2026-10-16')]
        for i, v in ((2, '2026-10-02'), (3, 'S'), (4, '$15,001 - $50,000'), (1, 'AMD')):
            row = list(base); row[i] = v
            res, mm = self.rec([ours(*row)], f)
            self.assertEqual((res['matched'], res['only_official'], res['only_fmp']), (0, 1, 1), v)

    def test_unparsed_field_cannot_match_and_is_parse_issue(self):
        o = [ours('Fields, Cleo', 'NVDA', '2026-10-01', 'P', 'Spouse/DC Over $1,000,000', '2026-10-16')]
        f = [fmp('Fields', 'Cleo', 'NVDA', '2026-10-01', 'Purchase', 'Spouse/DC Over $1,000,000', '2026-10-16')]
        res, mm = self.rec(o, f)
        self.assertEqual(res['matched'], 0)
        self.assertTrue(all(m['cause'] == 'parse_issue:amount' for m in mm))

    def test_no_fmp_rows_is_error(self):
        with self.assertRaises(RuntimeError):
            self.rec([], [])


# ── KAN-55: scope = filing days FMP covered; saved FMP House rows merged with the live page ──
class CoveredDays(unittest.TestCase):
    RUN = '2026-12-06'
    AMT = '$1,001 - $15,000'

    def test_only_filings_fmp_holds_count(self):
        f = [fmp('A', 'Bo', 'X', '2026-11-20', 'P', self.AMT, '2026-12-01'),
             fmp('C', 'Di', 'Y', '2026-11-21', 'P', self.AMT, '2026-12-03')]
        o = [ours('A, Bo', 'X', '2026-11-20', 'P', self.AMT, '2026-11-24'),   # signed 7 days before FMP posting: in
             ours('C, Di', 'Y', '2026-11-21', 'P', self.AMT, '2026-12-03'),
             ours('C, Di', 'Q', '2026-11-22', 'S', self.AMT, '2026-12-03'),   # same filing, FMP lacks the row
             ours('G, Hu', 'Z', '2026-11-25', 'P', self.AMT, '2026-12-03'),   # covered day, but no FMP filing for G: out
             ours('C, Di', 'W', '2026-10-25', 'S', self.AMT, '2026-11-10'),   # FMP filing more than 14 days later: out
             ours('J, Ko', 'V', '2026-11-01', 'S', self.AMT, '2026-11-02')]   # signed before lo-14: not in denominator
        res, mm = r.reconcile_house({'trades': o}, f, self.RUN)
        self.assertEqual(res['period'], ['2026-12-01', '2026-12-04'])
        self.assertEqual((res['matched'], res['only_official'], res['only_fmp']), (2, 1, 0))
        self.assertEqual((res['official_filings_in_period'], res['official_filings_covered']), (3, 2))
        self.assertEqual(res['filing_coverage_fmp'], 0.6667)
        self.assertFalse(any(m['key'][0] in ('g_h', 'j_k') for m in mm))
        o.append(ours('A, Bo', 'X', '2026-11-20', 'P', self.AMT, '2026-12-02', posted='2026-12-02'))  # own posted date ignored
        res, _ = r.reconcile_house({'trades': o[-1:]}, f[1:], self.RUN)
        self.assertEqual((res['in_scope_official'], res['official_filings_covered']), (0, 0))

    def test_coverage_none_without_official_filings(self):
        res, _ = r.reconcile_house({'trades': []}, [fmp('A', 'Bo', 'X', '2026-11-20', 'P', self.AMT, '2026-12-01')], self.RUN)
        self.assertIsNone(res['filing_coverage_fmp'])

    def test_saved_rows_merge_with_live_and_widen_scope(self):
        old = fmp('A', 'Bo', 'X', '2026-11-20', 'P', self.AMT, '2026-12-01')
        live = [fmp('C', 'Di', 'Y', '2026-11-21', 'P', self.AMT, '2026-12-03'), dict(old)]  # repeat of a saved row
        o = [ours('A, Bo', 'X', '2026-11-20', 'P', self.AMT, '2026-12-01'),
             ours('C, Di', 'Y', '2026-11-21', 'P', self.AMT, '2026-12-03')]
        with tempfile.TemporaryDirectory() as t, mock.patch.object(r.senate_fmp, 'get') as net:
            json.dump(live[:1], open(os.path.join(t, f'house-latest_{self.RUN}.json'), 'w'))
            json.dump([], open(os.path.join(t, f'senate-latest_{self.RUN}.json'), 'w'))
            p = os.path.join(t, 'trades.json'); json.dump({'trades': o}, open(p, 'w'))
            saved = os.path.join(t, 'house_fmp_last.json')
            json.dump({'as_of': '2026-12-01', 'source': 'FMP house-latest', 'trades': [old, dict(old)]}, open(saved, 'w'))
            with mock.patch.dict(os.environ, {'FMP_API_KEY': ''}):
                without = r.run(p, t, self.RUN)['runs'][0]
                withs = r.run(p, t, self.RUN, saved)['runs'][0]
                missing = r.run(p, t, self.RUN, os.path.join(t, 'nope.json'))['runs'][0]
            net.assert_not_called()
        self.assertEqual((without['matched'], without['period'][0]), (1, '2026-12-03'))
        self.assertEqual((withs['matched'], withs['only_official'], withs['only_fmp']), (2, 0, 0))
        self.assertEqual((withs['period'][0], withs['in_scope_fmp'], withs['filing_coverage_fmp']), ('2026-12-01', 2, 1.0))
        self.assertEqual(missing['matched'], 1)
        self.assertEqual(len(r.senate_fmp.merge_house_rows([old, dict(old)], live)), 2)

    def test_save_house_latest_merges_dedupes_prunes_and_keeps_as_of_on_empty(self):
        sf = r.senate_fmp
        old = fmp('Old', 'Al', 'K', '2025-10-01', 'P', self.AMT, '2025-10-20')     # past 400 days
        mid = fmp('A', 'Bo', 'X', '2026-11-20', 'P', self.AMT, '2026-12-01')
        new = fmp('C', 'Di', 'Y', '2026-11-21', 'P', self.AMT, '2026-12-03')
        with tempfile.TemporaryDirectory() as t:
            path = os.path.join(t, 'house_fmp_last.json')
            self.assertEqual(sf.load_house_saved(path), [])
            sf.save_house_latest([old, mid], path, today='2025-11-01')
            sf.save_house_latest([mid, new], path, today=self.RUN)
            d = json.load(open(path))
            self.assertEqual((d['as_of'], d['source']), (self.RUN, 'FMP house-latest'))
            self.assertEqual([x['lastName'] for x in d['trades']], ['C', 'A'])
            sf.save_house_latest([], path, today='2026-12-07')
            self.assertEqual(json.load(open(path))['as_of'], self.RUN)
            sf.save_house_latest([mid], path, keep_days=3, today=self.RUN)
            self.assertEqual([x['lastName'] for x in json.load(open(path))['trades']], ['C'])
            open(path, 'w').write('not json')
            self.assertEqual(sf.load_house_saved(path), [])

    def test_house_check_uses_given_rows_without_a_second_call(self):
        sf = r.senate_fmp
        with tempfile.TemporaryDirectory() as t, mock.patch.object(sf, 'get') as net:
            p = os.path.join(t, 'trades.json'); json.dump({'trades': []}, open(p, 'w'))
            res = sf.house_check(p, 'k', rows=[fmp('A', 'Bo', 'X', '2999-01-01', 'P', self.AMT, '2999-01-02')])
            net.assert_not_called()
        self.assertEqual(res['checked'], 1)


# ── KAN-55 qa: FMP cross-check from cached fixtures, scanned paper as fmp_fill ──
class CachedCrossCheck(unittest.TestCase):
    RUN = '2026-11-07'

    def test_cached_house_and_senate_with_paper_fill(self):
        amt = '$1,001 - $15,000'
        house_fmp = [fmp('Fields', 'Cleo', 'NVDA', '2026-10-01', 'Purchase', amt, '2026-10-16'),
                     fmp('McCaul', 'Michael', 'MSFT', '2026-10-03', 'Sale', amt, '2026-10-16'),
                     fmp('McCaul', 'Michael', 'AAPL', '2026-10-03', 'Purchase', amt, '2026-10-16'),
                     fmp('Nobody', 'Ann', 'KO', '2026-10-03', 'Purchase', amt, '2026-10-16')]
        senate = [fmp('Sen', 'A', 'X', '2026-10-01', 'Purchase', amt, '2026-10-20')] * 3
        trades = {'trades': [
            ours('Fields, Cleo', 'NVDA', '2026-10-01', 'P', amt, '2026-10-16'),
            # FMP gap fill of a scanned paper filing: labeled fmp_fill, never official.
            {**ours('McCaul, Michael', 'MSFT', '2026-10-03', 'S', amt, '2026-10-16'), 'via': 'fmp', 'source_label': 'fmp_fill'},
        ], 'house_parse_report': {'filings': 10, 'empty_count': 1,
                                  'empty': [{'name': 'McCaul, Michael', 'reason': 'scanned paper, no text layer'}]}}
        with tempfile.TemporaryDirectory() as t, mock.patch.object(r.senate_fmp, 'get') as live:
            json.dump(house_fmp, open(os.path.join(t, f'house-latest_{self.RUN}.json'), 'w'))
            json.dump(senate, open(os.path.join(t, f'senate-latest_{self.RUN}.json'), 'w'))
            p = os.path.join(t, 'trades.json'); json.dump(trades, open(p, 'w'))
            with mock.patch.dict(os.environ, {'FMP_API_KEY': ''}):
                rep = r.run(p, t, self.RUN)
            live.assert_not_called()
        h, s = rep['runs']
        self.assertEqual((h['matched'], h['only_official'], h['only_fmp']), (1, 0, 3))
        self.assertEqual(h['filing_completeness'], 0.9)
        causes = sorted(m['cause'] for m in rep['mismatches'] if m['side'] != 'both')
        self.assertEqual(causes, ['member_not_in_scope_ours', 'scanned_paper_fmp_fill', 'scanned_paper_fmp_fill'])
        # Paper rows stay only_fmp; the fill row is not counted as official.
        self.assertEqual(h['in_scope_official'], 1)
        self.assertEqual((s['chamber'], s['source_label'], s['only_fmp'], s['target'], s['match_rate']),
                         ('senate', 'fmp_fill', 3, None, None))

    def test_live_fetch_writes_cache_and_second_run_reads_it(self):
        rows = [fmp('A', 'B', 'X', '2026-10-01', 'P', '$1,001 - $15,000', '2026-10-16')]
        with tempfile.TemporaryDirectory() as t, mock.patch.dict(os.environ, {'FMP_API_KEY': 'k'}), \
                mock.patch.object(r.senate_fmp, 'get', return_value=rows) as live, mock.patch.object(r.time, 'sleep'):
            self.assertEqual(r.fmp_rows('house-latest', t, self.RUN), (rows, 'live'))
            self.assertEqual(r.fmp_rows('house-latest', t, self.RUN), (rows, 'cache'))
            self.assertEqual(live.call_count, 1)

    def test_no_key_and_no_cache_reports_error(self):
        with tempfile.TemporaryDirectory() as t, mock.patch.dict(os.environ, {'FMP_API_KEY': ''}):
            p = os.path.join(t, 'trades.json'); json.dump({'trades': []}, open(p, 'w'))
            rep = r.run(p, t, self.RUN)
        self.assertEqual([x['status'] for x in rep['runs']], ['error', 'error'])


# ── KAN-55 qa: the FMP key never reaches logs or the report ─────────────────
class KeyNeverLeaks(unittest.TestCase):
    KEY = 'FAKEKEY-qa-7f3c9d1e'

    def run_cli(self, fake_get):
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as t, mock.patch.dict(os.environ, {'FMP_API_KEY': self.KEY}), \
                mock.patch.object(r.senate_fmp.requests, 'get', side_effect=fake_get), \
                mock.patch.object(r.senate_fmp.time, 'sleep'), mock.patch.object(r.time, 'sleep'), \
                redirect_stdout(out), redirect_stderr(out):
            p = os.path.join(t, 'trades.json'); json.dump({'trades': []}, open(p, 'w'))
            o = os.path.join(t, 'rep.json')
            r.main(['--trades', p, '--fmp-cache', os.path.join(t, 'c'), '--out', o, '--run-date', '2026-11-07'])
            files = ''.join(open(os.path.join(dp, f)).read() for dp, _, fs in os.walk(t) for f in fs)
        return out.getvalue(), files

    def check(self, fake_get):
        logs, files = self.run_cli(fake_get)
        self.assertNotIn(self.KEY, logs)
        self.assertNotIn(self.KEY, files)
        return logs, files

    def test_success(self):
        row = fmp('A', 'B', 'X', '2026-10-01', 'P', '$1,001 - $15,000', '2026-10-16')
        resp = mock.Mock(status_code=200, json=lambda: [row])
        self.check(lambda url, params=None, **kw: resp)

    def test_http_error(self):
        self.check(lambda url, params=None, **kw: mock.Mock(status_code=401))

    def test_network_error_with_key_in_message(self):
        def boom(url, params=None, **kw):
            raise r.senate_fmp.requests.ConnectionError(f'{url}?apikey={params["apikey"]}')
        self.check(boom)

    def test_bad_json_body(self):
        def bad(url, params=None, **kw):
            def j():
                return json.loads('<html>apikey=' + params['apikey'])  # real decode error text
            return mock.Mock(status_code=200, json=j)
        logs, files = self.check(bad)
        self.assertIn('JSONDecodeError', files)

    def test_dryrun_wrapper_prints_no_key(self):
        row = fmp('A', 'B', 'X', '2026-10-01', 'P', '$1,001 - $15,000', '2026-10-16')
        with tempfile.TemporaryDirectory() as t:
            p = os.path.join(t, 'trades.json'); json.dump({'trades': []}, open(p, 'w'))
            env = {**os.environ, 'FMP_API_KEY': self.KEY, 'PYTHONPATH': t}
            # sitecustomize stubs the network so the wrapper runs offline
            open(os.path.join(t, 'sitecustomize.py'), 'w').write(
                'import requests\nfrom unittest import mock\n'
                f'requests.get = lambda *a, **k: mock.Mock(status_code=200, json=lambda: [{row!r}])\n')
            res = subprocess.run([sys.executable, os.path.join(HERE, 'recon_dryrun.py'), '--trades', p,
                                  '--fmp-cache', os.path.join(t, 'c'), '--out', os.path.join(t, 'o.json')],
                                 env=env, capture_output=True, text=True, timeout=60)
            files = ''.join(open(os.path.join(dp, f)).read() for dp, _, fs in os.walk(t) for f in fs if f.endswith('.json'))
        self.assertNotIn(self.KEY, res.stdout + res.stderr + files)
        self.assertIn('House match rate', res.stdout)


if __name__ == '__main__':
    unittest.main()
