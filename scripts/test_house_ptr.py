"""Offline tests for scripts/house_ptr.py. Run: python3 -m unittest scripts/test_house_ptr.py"""
import contextlib, io, json, os, runpy, sys, tempfile, unittest
from unittest import mock
import requests
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import house_ptr as h  # noqa: E402


class CheckDate(unittest.TestCase):
    def test_year_typo_is_corrected_and_original_kept(self):
        t = h.check_date({'date': '2026-12-26', 'filed': '2026-02-09'})
        self.assertEqual((t['date'], t['date_as_filed']), ('2025-12-26', '2026-12-26'))
        self.assertNotIn('date_suspect', t)

    def test_normal_trade_untouched(self):
        t = h.check_date({'date': '2026-10-02', 'filed': '2026-10-27'})
        self.assertEqual(t, {'date': '2026-10-02', 'filed': '2026-10-27'})

    def test_unexplained_future_date_is_flagged_not_changed(self):
        t = h.check_date({'date': '2026-10-20', 'filed': '2026-10-02'})
        self.assertEqual((t['date'], t.get('date_suspect')), ('2026-10-20', True))

    def test_missing_dates_ignored(self):
        self.assertEqual(h.check_date({'date': '', 'filed': '2026-10-02'}), {'date': '', 'filed': '2026-10-02'})

    def test_leap_day_prior_year_does_not_exist_is_flagged(self):
        t = h.check_date({'date': '2028-02-29', 'filed': '2028-02-10'})
        self.assertEqual((t['date'], t.get('date_suspect')), ('2028-02-29', True))
        self.assertNotIn('date_as_filed', t)

    def test_leap_year_correction_across_new_year(self):
        t = h.check_date({'date': '2025-02-28', 'filed': '2024-04-01'})
        self.assertEqual(t['date'], '2024-02-28')

    def test_gap_boundary(self):
        self.assertIn('date_as_filed', h.check_date({'date': '2026-11-01', 'filed': '2026-03-01'}))  # 120 days
        self.assertIn('date_suspect', h.check_date({'date': '2026-10-31', 'filed': '2026-03-01'}))  # 121 days

    def test_same_day_untouched(self):
        self.assertEqual(h.check_date({'date': '2026-10-02', 'filed': '2026-10-02'}), {'date': '2026-10-02', 'filed': '2026-10-02'})


class _Resp:
    def __init__(self, status=200, text='', content=b''):
        self.status_code, self.text, self.content = status, text, content


SEARCH = """<table><tr><th>h</th></tr>
<tr><td>Hon.. Sessions, Pete</td><td>TX</td><td>2026</td><td><a href="public_disc/ptr-pdfs/2026/1.pdf">PTR</a></td></tr>
<tr><td>Hon.. McCaul, Michael T.</td><td>TX</td><td>2026</td><td><a href="public_disc/ptr-pdfs/2026/2.pdf">PTR</a></td></tr>
<tr><td>Hon.. Paper, Filer</td><td>CA</td><td>2026</td><td>no link</td></tr>
<tr><td>Hon.. Down, Server</td><td>CA</td><td>2026</td><td><a href="public_disc/ptr-pdfs/2026/3.pdf">PTR</a></td></tr>
</table>"""


class _Page:
    def __init__(self, text, tables):
        self._t, self._tb = text, tables
    def extract_text(self): return self._t
    def extract_tables(self): return self._tb


class _Pdf:
    def __init__(self, pages): self.pages = pages
    def __enter__(self): return self
    def __exit__(self, *a): return False


PDFS = {
    b'1': [_Page('Digitally Signed: Pete Sessions , 02/09/2026',
                 [[['SP', '', 'Verizon (VZ) [ST]', 'S', '12/26/2026', '01/05/2026', '$1,001 - $15,000']]])],
    b'2': [_Page('', [])],  # scanned paper filing
}


class _Session:
    def __init__(self): self.calls = {}
    def get(self, url, **kw):
        self.calls[url] = self.calls.get(url, 0) + 1
        if url.endswith('ViewSearch'):
            return _Resp(text='<input name="__RequestVerificationToken" value="x">')
        if url.endswith('3.pdf'):
            raise requests.Timeout()
        return _Resp(content=url[-5:-4].encode())
    def post(self, url, **kw):
        return _Resp(text=SEARCH)


class ScrapeReport(unittest.TestCase):
    def test_returns_trades_and_report_and_warns(self):
        sess, logs = _Session(), []
        with mock.patch.object(h.requests, 'Session', return_value=sess), \
             mock.patch.object(h.pdfplumber, 'open', side_effect=lambda b: _Pdf(PDFS[b.getvalue()])), \
             mock.patch.object(h.time, 'sleep'):
            trades, report = h.scrape(2026, log=logs.append)
        self.assertEqual(len(trades), 1)
        t = trades[0]
        self.assertEqual((t['ticker'], t['date'], t['date_as_filed'], t['filed']), ('VZ', '2025-12-26', '2026-12-26', '2026-02-09'))
        self.assertEqual(report['filings'], 3)
        self.assertEqual(report['date_corrected'], 1)
        reasons = {e['name']: e['reason'] for e in report['empty']}
        self.assertEqual(set(reasons), {'McCaul, Michael T.', 'Paper, Filer', 'Down, Server'})
        self.assertIn('no text layer', reasons['McCaul, Michael T.'])
        self.assertEqual(reasons['Down, Server'], 'download failed (Timeout)')
        self.assertEqual(sess.calls[h.BASE + '/public_disc/ptr-pdfs/2026/3.pdf'], 2)  # one retry
        self.assertEqual(sum(1 for l in logs if l.startswith('::warning::No trades from')), 2)
        import json; json.dumps(report)  # serializable into trades.json


def _letters(i):
    """Distinct 5 letter ticker per i."""
    out = ''
    for _ in range(4):
        i, r = divmod(i, 26)
        out += chr(65 + r)
    return 'Q' + out


def _row(ticker='AAPL', owner='SP', account=None, amount='$1,001 - $15,000', name='Apple Inc.', date='05/03/2023'):
    asset = f'{name} ({ticker}) [ST]' if ticker else f'{name} [ST]'
    if account:
        asset += f'\nS O: {account}'
    return ['', owner, asset, 'P', date, '05/20/2023', amount]


class _OneFiling(_Session):
    def post(self, url, **kw):
        return _Resp(text='<table><tr><th>h</th></tr><tr><td>Hon.. McBath, Lucy</td><td>GA</td><td>2026</td>'
                          '<td><a href="public_disc/ptr-pdfs/2026/1.pdf">PTR</a></td></tr></table>')


def _mocks(rows):
    pdf = _Pdf([_Page('Digitally Signed: Lucy McBath , 06/09/2023', [rows])])
    return (mock.patch.object(h.requests, 'Session', return_value=_OneFiling()),
            mock.patch.object(h.pdfplumber, 'open', side_effect=lambda b: pdf))


def _scrape(rows):
    a, b = _mocks(rows)
    with a, b:
        return h.scrape(2026, log=lambda *_: None)


MANY = 6729


class NoCap(unittest.TestCase):
    """Bug 268: every trade read is saved, however many there are."""

    def _check(self, saved, trades):
        self.assertEqual(len(saved), MANY)
        self.assertEqual({t['ticker'] for t in saved}, {t['ticker'] for t in trades})

    def test_scrape_then_write_output_both_modes(self):
        trades, report = _scrape([_row(_letters(i)) for i in range(MANY)])
        self.assertEqual(len(trades), MANY)
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'trades.json')
            h.write_output(trades, report, p)
            with open(p) as f:
                out = json.load(f)
            self._check(out['trades'], trades)
            self.assertEqual(out['house_count'], len(out['trades']))
            h.write_output(trades, report, p, plain=True)
            with open(p) as f:
                self._check(json.load(f), trades)

    def test_command_line_saves_all_read(self):
        rows = [_row(_letters(i)) for i in range(MANY)]
        with tempfile.TemporaryDirectory() as d:
            for extra in ([], ['--plain']):
                p = os.path.join(d, 'out.json')
                a, b = _mocks(rows)
                out = io.StringIO()
                with a, b, mock.patch.object(sys, 'argv', ['house_ptr.py', '--year', '2026', '--out', p] + extra), \
                        contextlib.redirect_stdout(out):
                    runpy.run_path(h.__file__, run_name='__main__')
                with open(p) as f:
                    saved = json.load(f)
                self.assertEqual(len(saved if extra else saved['trades']), MANY)
                self.assertIn(f'Saved {MANY} trades', out.getvalue())


class DedupCounts(unittest.TestCase):
    def _run(self, *rows):
        trades, report = _scrape(list(rows))
        for t in trades:
            self.assertFalse([k for k in t if k.startswith('_')])
        return trades, report['dedup']

    def _expect(self, rows, **want):
        trades, d = self._run(*rows)
        base = {'rows_parsed': len(rows), 'merged': len(rows) - len(trades), 'identical': 0,
                'differ_owner': 0, 'differ_account': 0, 'differ_amount': 0}
        self.assertEqual(d, {**base, **want})
        return trades

    def test_identical_copy(self):
        self.assertEqual(len(self._expect([_row(), _row()], identical=1)), 1)

    def test_different_owner(self):
        self._expect([_row(owner='SP'), _row(owner='JT')], differ_owner=1)

    def test_empty_owner_is_the_member(self):
        self._expect([_row(owner=''), _row(owner='SP')], differ_owner=1)

    def test_different_account(self):
        self._expect([_row(account='IRA'), _row(account='Brokerage')], differ_account=1)

    def test_different_amount(self):
        self._expect([_row(), _row(amount='$15,001 - $50,000')], differ_amount=1)

    def test_one_row_can_differ_in_several_fields(self):
        self._expect([_row(account='A'), _row(owner='JT', account='B', amount='$15,001 - $50,000')],
                     differ_owner=1, differ_account=1, differ_amount=1)

    def test_unknown_account_or_amount_is_not_a_difference(self):
        self._expect([_row(account='IRA'), _row()], identical=1)
        self._expect([_row(), _row(amount='')], identical=1)

    def test_no_ticker_copy_of_stock_row(self):
        kept = self._expect([_row(), _row(ticker='')], identical=1)
        self.assertEqual(kept[0]['ticker'], 'AAPL')

    def test_collapsed_copy_has_unknown_owner_and_account(self):
        collapsed = ['SP Apple Inc. [ST] P 05/03/2023 05/20/2023 $1,001 - $15,000', '', '', '', '', '', '']
        self._expect([_row(account='IRA'), collapsed], identical=1)

    def test_kept_rows_are_unchanged(self):
        alone, _ = self._run(_row(account='IRA'))
        merged, _ = self._run(_row(account='IRA'), _row(owner='JT', account='B', amount='$15,001 - $50,000'))
        self.assertEqual(merged, alone)
        self.assertEqual(set(alone[0]), {'date', 'filed', 'representative', 'ticker', 'type', 'amount',
                                         'description', 'private', 'kind', 'source'})


class OcrRows(unittest.TestCase):
    def test_typed_rows_parse(self):
        text = "Apple Inc. (AAPL) SP P 09/12/2026 09/20/2026 $1,001 - $15,000\nMicrosoft (MSFT) JT S 9/15/26 9/22/26\n"
        rows = h.ocr_rows(text)
        self.assertEqual([(r[1], r[2]) for r in rows], [('P', '09/12/2026'), ('S', '09/15/2026')])
        self.assertTrue(rows[0][0].endswith('(AAPL)'))

    def test_partial_sale_and_zero_for_o(self):
        rows = h.ocr_rows("Oracle (0RCL) Partial Sale 10/02/2026 10/05/2026")
        self.assertEqual((rows[0][0][-6:], rows[0][1]), ('(ORCL)', 'S (partial)'))

    def test_noise_gives_no_row(self):
        self.assertEqual(h.ocr_rows("Asset Owner Type Date\nSignature 10/28/2026\nApple (AAPL) 13/45/2026 P"), [])
        self.assertEqual(h.ocr_rows("Apple (AAPL) 09/12/2026 no type"), [])

    @unittest.skipUnless(h.ocr_available(), 'tesseract or pdftoppm missing')
    def test_scanned_pdf_end_to_end(self):
        import io
        from PIL import Image, ImageDraw, ImageFont
        img = Image.new('L', (2550, 500), 255)
        try:
            f = ImageFont.truetype('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf', 40)
        except OSError:
            f = ImageFont.load_default()
        ImageDraw.Draw(img).text((80, 200), "Apple Inc. (AAPL)  SP  P  09/12/2026  09/20/2026  $1,001 - $15,000", fill=0, font=f)
        b = io.BytesIO(); img.save(b, 'PDF', resolution=300)
        rows = h.ocr_rows(h.ocr_pdf_text(b.getvalue()))
        self.assertEqual([(r[1], r[2]) for r in rows], [('P', '09/12/2026')])


if __name__ == '__main__':
    unittest.main()
