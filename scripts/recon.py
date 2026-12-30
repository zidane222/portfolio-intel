"""House trade reconciliation against FMP (KAN-55, recon_v2). Method: docs/plans/recon-metrics.md.

Official House Clerk rows are the source of truth. FMP is a cross-check. Senate is FMP only
(source_label fmp_fill), reported separately with no target. The Senate site is never called.

Usage:
  python3 scripts/recon.py --trades trades.json (alias --house) --fmp-cache .fmp_cache --out recon_report.json
Needs FMP_API_KEY in the environment unless today's FMP responses are already cached. The key is
never printed or logged. Writes only the --out file and the cache directory.
"""
import argparse, collections, datetime, json, os, re, sys, time, unicodedata, uuid

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import senate_fmp  # noqa: E402  (the only FMP client)

TARGET = float(os.environ.get('RECON_TARGET') or 0.99)  # owner target 2026-12-06: 99%
LAG_DAYS = 2
NEAR_DAYS = 7
OWNERS = ('SP', 'JT', 'DC')
SKIP = {'ST', 'OT', 'SP', 'JT', 'OP', 'PT', 'RE', 'CO', 'FX', 'HE', 'PE', 'CS', 'PS'}

# ── normalization (section 2) ──────────────────────────────────────────────
_TITLES = {'hon', 'rep', 'representative', 'sen', 'dr', 'mr', 'mrs', 'ms', 'jr', 'sr', 'ii', 'iii', 'iv'}
NICK = {'bill': 'william', 'bob': 'robert', 'dick': 'richard', 'jim': 'james', 'chuck': 'charles',
        'ted': 'edward', 'mike': 'michael', 'pete': 'peter'}


def _safe_err(e):
    """Error text for the report: class name plus message with the FMP key removed."""
    msg = str(e)[:200]
    key = os.environ.get('FMP_API_KEY') or ''
    if key:
        msg = msg.replace(key, '[redacted]')
    return f'{type(e).__name__}: {msg}'


def _fold(s):
    s = unicodedata.normalize('NFKD', str(s or '')).encode('ascii', 'ignore').decode().lower()
    return re.sub(r'\s+', ' ', s).strip()


def _words(s):
    return [w for w in re.split(r'[\s.]+', _fold(s)) if w and w not in _TITLES]


def norm_member(name='', last=None, first=None):
    """'Last, First Middle', 'First Last', or FMP last/first -> 'last_f'. '' if unknown."""
    if last is not None:
        ln, fn = _words(last), _words(first)
    else:
        raw = _fold(name)
        raw = re.sub(r'^(hon\.+|rep\.|sen\.)\s*', '', raw)
        if ',' in raw:
            a, b = raw.split(',', 1)
            ln, fn = _words(a), _words(b)
        else:
            w = _words(raw)
            ln, fn = w[-1:], w[:-1]
    ln = [w.strip(',') for w in ln if w.strip(',') not in _TITLES]
    fn = [w.strip(',') for w in fn if w.strip(',') not in _TITLES]
    if not ln:
        return ''
    f = NICK.get(fn[0], fn[0]) if fn else ''
    return '-'.join(ln) + '_' + f[:1]


def norm_ticker(sym, ocr=False):
    s = str(sym or '').strip().upper()
    s = re.sub(r'^(NYSEARCA|NASDAQ|NYSE):\s*', '', s)
    s = re.sub(r'(\.US|:US)$', '', s)
    if s in ('', '--', 'N/A'):
        return ''
    if ocr:
        s = s.replace('0', 'O')
    s = senate_fmp.norm_ticker(s)
    if s in ('', '--', 'N/A') or s in SKIP:
        return ''
    return s


def ticker_slot(sym, asset, ocr=False):
    t = norm_ticker(sym, ocr)
    if t:
        return t
    w = senate_fmp._company_words(asset)
    return 'name:' + ' '.join(w) if w else ''


def norm_date(s, filed=''):
    s = str(s or '').strip()
    d = None
    if re.match(r'^\d{4}-\d{2}-\d{2}', s):
        d = s[:10]
    else:
        m = re.fullmatch(r'(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{2}|\d{4})', s)
        if m:
            mo, dy, yr = (int(x) for x in m.groups())
            yr = yr + 2000 if yr < 100 else yr
            d = f'{yr:04d}-{mo:02d}-{dy:02d}'
    if not d:
        return ''
    try:
        datetime.date.fromisoformat(d)
    except ValueError:
        return ''
    f = str(filed or '')[:10]
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}', f) and d > f:
        return ''
    return d


def norm_type(s):
    t = re.sub(r'\s+', ' ', str(s or '').strip().lower())
    if t in ('p', 'purchase'):
        return 'P'
    if t in ('s', 'sale', 'sale (full)', 's (partial)', 'partial sale', 'sale (partial)'):
        return 'S'
    if t in ('e', 'exchange'):
        return 'E'
    return ''


def is_partial(s):
    return 'partial' in str(s or '').lower()


BANDS = [(1001, '1K-15K'), (15001, '15K-50K'), (50001, '50K-100K'), (100001, '100K-250K'), (250001, '250K-500K'),
         (500001, '500K-1M'), (1000001, '1M-5M'), (5000001, '5M-25M'), (25000001, '25M-50M'), (50000001, '50M+')]


def amount_band(text):
    s = str(text or '')
    s = re.sub(r'\([A-Z.\-]{1,7}\)|\[[A-Z]{2}\]', ' ', s)
    s = re.sub(r'Spouse/DC Over \$1,000,000', ' ', s, flags=re.I)
    s = re.sub(r'\b(SP|JT|DC|Spouse|Joint|Dependent Child)\b', ' ', s)
    s = re.sub(r'\s+', ' ', s).strip()
    if re.search(r'Over \$50,000,000|\$50,000,001|>\s*\$50M', s, re.I):
        return '50M+'
    m = re.search(r'\$\s*([\d,]+)\s*(?:-|$)', s) or re.search(r'\$\s*([\d,]+)', s)
    if not m:
        return ''
    try:
        lo = int(m.group(1).replace(',', ''))
    except ValueError:
        return ''
    band = ''
    for start, label in BANDS:
        if lo >= start - 1:  # some filers write $1,000 or $15,000 as the lower bound
            band = label
    return band if lo >= 1000 else ''


def trade_key(member, sym, asset, date, typ, amount, filed='', ocr=False):
    k = (member, ticker_slot(sym, asset, ocr), norm_date(date, filed), norm_type(typ), amount_band(amount))
    return k, [n for n, v in zip(('member', 'ticker', 'date', 'type', 'amount'), k) if not v]


# ── FMP access, with a daily disk cache ─────────────────────────────────────
_last_call = [0.0]
MIN_GAP = 1.5  # seconds between live FMP calls; senate_fmp.get already backs off on 429


def fmp_rows(path, cache_dir, today):
    os.makedirs(cache_dir, exist_ok=True)
    f = os.path.join(cache_dir, f'{re.sub(r"[^a-z-]", "", path)}_{today}.json')
    if os.path.exists(f):
        with open(f) as fh:
            return json.load(fh), 'cache'
    k = os.environ.get('FMP_API_KEY', '').strip()
    if not k:
        raise RuntimeError('FMP_API_KEY is not set and no cached FMP response for today')
    wait = MIN_GAP - (time.time() - _last_call[0])
    if wait > 0:
        time.sleep(wait)
    rows = senate_fmp.get(path, {'page': 0}, k)
    _last_call[0] = time.time()
    with open(f + '.tmp', 'w') as fh:
        json.dump(rows, fh)
    os.replace(f + '.tmp', f)
    return rows, 'live'


# ── House reconciliation ────────────────────────────────────────────────────
def _plus(day, n):
    return (datetime.date.fromisoformat(day) + datetime.timedelta(days=n)).isoformat()


def official_rows(d):
    return [t for t in d.get('trades', []) if t.get('source', 'house') == 'house' and t.get('via') != 'fmp']


def posted_dates(ours, fmp):
    """Clerk posting date per (member, signature date). Use the row's own 'posted' when present;
    otherwise FMP's disclosureDate for the same member within 14 days after signing (FMP's date is the
    Clerk posting date); otherwise the signature date, which is never later than the posting date."""
    by_member = collections.defaultdict(list)
    for r in fmp:
        m = norm_member(last=r.get('lastName'), first=r.get('firstName'))
        dd = (r.get('disclosureDate') or '')[:10]
        if m and dd:
            by_member[m].append(dd)
    out = {}
    for t in ours:
        m, f = norm_member(t.get('representative')), (t.get('filed') or '')[:10]
        if (m, f) in out:
            continue
        p = t.get('posted') or ''
        if not p and re.fullmatch(r'\d{4}-\d{2}-\d{2}', f):
            cand = sorted(x for x in by_member.get(m, []) if f <= x <= _plus(f, 14))
            p = cand[0] if cand else f
        out[(m, f)] = p
    return out


def fmp_posted(ours, fmp, lo, hi):
    """Per (member, signature date): the earliest FMP disclosureDate for the same member, 0 to 14 days
    after signing, inside [lo, hi]. Missing means FMP holds no matching House filing (no fallback)."""
    by_member = collections.defaultdict(list)
    for r in fmp:
        m = norm_member(last=r.get('lastName'), first=r.get('firstName'))
        dd = (r.get('disclosureDate') or '')[:10]
        if m and dd and lo <= dd <= hi:
            by_member[m].append(dd)
    out = {}
    for t in ours:
        m, f = norm_member(t.get('representative')), (t.get('filed') or '')[:10]
        if (m, f) in out or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', f):
            continue
        cand = sorted(x for x in by_member.get(m, []) if f <= x <= _plus(f, 14))
        if cand:
            out[(m, f)] = cand[0]
    return out


def _raw(t, side):
    if side == 'official':
        return {'member': t.get('representative'), 'ticker': t.get('ticker'), 'asset': t.get('description'),
                'date': t.get('date'), 'type': t.get('type'), 'amount': t.get('amount'), 'owner': t.get('owner', ''),
                'filed': t.get('filed'), 'partial': is_partial(t.get('type'))}
    return {'member': f"{t.get('lastName', '')}, {t.get('firstName', '')}", 'ticker': t.get('symbol'),
            'asset': t.get('assetDescription'), 'date': (t.get('transactionDate') or '')[:10], 'type': t.get('type'),
            'amount': t.get('amount'), 'owner': t.get('owner', ''), 'filed': (t.get('disclosureDate') or '')[:10],
            'partial': is_partial(t.get('type'))}


def reconcile_house(d, fmp, run_date):
    ours = official_rows(d)
    fills = [t for t in d.get('trades', []) if t.get('via') == 'fmp']
    paper = {norm_member(t.get('representative')) for t in fills}
    paper |= {norm_member(e.get('name')) for e in (d.get('house_parse_report') or {}).get('empty', [])
              if 'no text layer' in str(e.get('reason', ''))}
    lo = min(((r.get('disclosureDate') or '')[:10] for r in fmp if r.get('disclosureDate')), default='')
    hi = _plus(run_date, -LAG_DAYS)
    if not lo:
        raise RuntimeError('FMP returned no House rows')

    def in_scope(p):
        return bool(p) and lo <= p <= hi

    # Filing scope: an official filing counts only if FMP holds a House filing for the same member posted
    # 0 to 14 days after our signature date, inside [lo, hi]. The signature-date fallback never counts.
    fposted = fmp_posted(ours, fmp, lo, hi)
    sign_lo = _plus(lo, -14)
    filings_all, filings_cov = set(), set()
    left, right, issues = [], [], []
    for t in ours:
        m, f = norm_member(t.get('representative')), (t.get('filed') or '')[:10]
        if f and sign_lo <= f <= hi:
            filings_all.add((m, f))
        p = fposted.get((m, f))
        if not p:
            continue
        filings_cov.add((m, f))
        k, bad = trade_key(m, t.get('ticker'), t.get('description'), t.get('date'), t.get('type'), t.get('amount'),
                           t.get('filed'), ocr=bool(t.get('ocr')))
        left.append((k, bad, t))
    for r in fmp:
        if not in_scope((r.get('disclosureDate') or '')[:10]):
            continue
        m = norm_member(last=r.get('lastName'), first=r.get('firstName'))
        k, bad = trade_key(m, r.get('symbol'), r.get('assetDescription'), r.get('transactionDate'), r.get('type'),
                           r.get('amount'), r.get('disclosureDate'))
        right.append((k, bad, r))

    # Pair by count on the full key. A key with an empty field cannot match.
    pool = collections.defaultdict(list)
    for i, (k, bad, _) in enumerate(right):
        if not bad:
            pool[k].append(i)
    pairs, used, only_o = [], set(), []
    for k, bad, t in left:
        if not bad and pool.get(k):
            j = pool[k].pop(0)
            used.add(j)
            pairs.append((k, t, right[j][2]))
        else:
            only_o.append((k, bad, t))
    only_f = [x for j, x in enumerate(right) if j not in used]

    log = []
    for k, t, r in pairs:
        a, b = _raw(t, 'official'), _raw(r, 'fmp')
        diff = {f: [a[f], b[f]] for f in ('owner', 'filed', 'asset', 'amount', 'partial') if (a[f] or '') != (b[f] or '')}
        if diff:
            log.append({'key': list(k), 'side': 'both', 'raw_diff': diff, 'cause': 'matched_raw_difference'})

    members_ours = {k[0] for k, _, _ in left}
    mism = []
    for k, bad, r in only_f:
        if bad:
            cause = 'parse_issue:' + ','.join(bad)
        elif k[0] in paper:
            cause = 'scanned_paper_fmp_fill'
        elif k[0] not in members_ours:
            cause = 'member_not_in_scope_ours'
        else:
            near = [x for x, _, _ in only_o if x[0] == k[0] and x[1] == k[1]]
            cause = 'field_differs' if near else 'trade_missing_in_parsed_filing'
        mism.append({'key': list(k), 'side': 'only_fmp', 'raw_diff': {'fmp': _raw(r, 'fmp')}, 'cause': cause})
    for k, bad, t in only_o:
        cause = ('parse_issue:' + ','.join(bad)) if bad else 'not_in_fmp_or_fmp_lag'
        mism.append({'key': list(k), 'side': 'only_official', 'raw_diff': {'official': _raw(t, 'official')}, 'cause': cause})

    matched, n_o, n_f = len(pairs), len(only_o), len(only_f)
    union = matched + n_o + n_f
    rate = round(matched / union, 4) if union else None
    filings = (d.get('house_parse_report') or {}).get('filings') or 0
    empty = (d.get('house_parse_report') or {}).get('empty_count') or 0
    return {
        'chamber': 'house', 'source_label': 'official', 'match_rate': rate, 'matched': matched,
        'only_official': n_o, 'only_fmp': n_f,
        'filing_completeness': round((filings - empty) / filings, 4) if filings else None,
        'target': TARGET, 'status': 'no_data' if rate is None else ('ok' if rate >= TARGET else 'below_target'),
        'error': None, 'period': [lo, hi], 'in_scope_official': len(left), 'in_scope_fmp': len(right),
        'filing_coverage_fmp': round(len(filings_cov) / len(filings_all), 4) if filings_all else None,
        'official_filings_in_period': len(filings_all), 'official_filings_covered': len(filings_cov),
        'fmp_filing_days': len({(r.get('disclosureDate') or '')[:10] for r in fmp if in_scope((r.get('disclosureDate') or '')[:10])}),
    }, mism + log


def senate_result(rows):
    return {'chamber': 'senate', 'source_label': 'fmp_fill', 'match_rate': None, 'matched': 0, 'only_official': 0,
            'only_fmp': len(rows), 'filing_completeness': None, 'target': None, 'status': 'reported', 'error': None}


def run(house_path, cache_dir, run_date=None, fmp_saved=None):
    run_date = run_date or datetime.date.today().isoformat()
    base = {'run_id': str(uuid.uuid4()), 'run_at': datetime.datetime.now(datetime.timezone.utc).isoformat()}
    results, mism = [], []
    try:
        with open(house_path) as fh:
            d = json.load(fh)
        fmp, _ = fmp_rows('house-latest', cache_dir, run_date)
        fmp = senate_fmp.merge_house_rows(senate_fmp.load_house_saved(fmp_saved), fmp)
        res, mm = reconcile_house(d, fmp, run_date)
        results.append({**base, **res}); mism += mm
    except Exception as e:  # report the error, never its secrets: messages here never hold the key
        results.append({**base, 'chamber': 'house', 'source_label': 'official', 'match_rate': None, 'matched': 0,
                        'only_official': 0, 'only_fmp': 0, 'filing_completeness': None, 'target': TARGET,
                        'status': 'error', 'error': _safe_err(e)})
    try:
        srows, _ = fmp_rows('senate-latest', cache_dir, run_date)
        results.append({**base, **senate_result(srows)})
    except Exception as e:
        results.append({**base, **senate_result([]), 'status': 'error', 'error': _safe_err(e)})
    return {'runs': results, 'mismatches': mism}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('--trades', '--house', dest='house', required=True, help='House trades.json')
    ap.add_argument('--fmp-cache', default='.fmp_cache')
    ap.add_argument('--out', default='recon_report.json')
    ap.add_argument('--fmp-saved', help='house_fmp_last.json: saved FMP House rows, merged with the live page')
    ap.add_argument('--run-date', help='YYYY-MM-DD, default today (UTC)')
    a = ap.parse_args(argv)
    if a.run_date and not re.fullmatch(r'\d{4}-\d{2}-\d{2}', a.run_date):
        ap.error('--run-date must be YYYY-MM-DD')
    rep = run(a.house, a.fmp_cache, a.run_date, a.fmp_saved)
    with open(a.out, 'w') as fh:
        json.dump(rep, fh)
    for r in rep['runs']:
        print(f"::notice::recon {r['chamber']} ({r['source_label']}): status {r['status']}, match_rate {r['match_rate']}, "
              f"matched {r['matched']}, only_official {r['only_official']}, only_fmp {r['only_fmp']}"
              + (f", filing_coverage_fmp {r.get('filing_coverage_fmp')}" if r['chamber'] == 'house' else ''))
    return rep


if __name__ == '__main__':
    main()
