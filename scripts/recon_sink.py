#!/usr/bin/env python3
"""Reconciliation sink (KAN-55): alerts, run records and the mismatch learning queue.

Everything here is a no-op unless the recon_v2 flag is on (env RECON_V2=true, set from the
scripts/flags.py output in fetch_trades.yml). Every call fails soft: one log line with the
error class only, never a key, a URL or a response body.

  alert(run_result)                    GitHub issue through the SOC monitor's sender (soc_monitor.gh_api)
  write_run(run_result)                Supabase recon_runs + BigQuery recon_runs (append)
  queue_mismatches(mismatches, run_id) Supabase recon_queue + BigQuery recon_queue (append)

Env (same names as history_load.py and soc_monitor.py):
  SUPABASE_URL, SUPABASE_SERVICE_KEY, BQ_PROJECT [, BQ_DATASET], GITHUB_TOKEN, GITHUB_REPOSITORY

Usage:
  python3 scripts/recon_sink.py --in recon_out.json [--stores all|supabase|bigquery] [--no-alert]
  recon_out.json: {"runs": [run_result, ...], "mismatches": [mismatch, ...]}
  (mismatches belong to the House run; a "run_id" field on a mismatch overrides that)
"""
import argparse
import datetime as dt
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

RUN_TABLE = 'recon_runs'
QUEUE_TABLE = 'recon_queue'
ALERT_LABEL = 'recon-alert'
RUN_FIELDS = ('run_id', 'run_at', 'chamber', 'source_label', 'match_rate', 'matched', 'only_official',
              'only_fmp', 'filing_completeness', 'target', 'status', 'error')
SIDES = ('official', 'fmp', 'both')
# Public filing fields only. Anything else in raw_diff is dropped before it is stored.
PUBLIC_FIELDS = ('chamber', 'member', 'representative', 'ticker', 'asset', 'description', 'kind', 'type',
                 'tx_type', 'amount', 'amount_low', 'amount_high', 'date', 'traded', 'filed', 'owner',
                 'filing_id', 'doc_id', 'source')
RUN_SCHEMA = [('run_id', 'STRING', 'REQUIRED'), ('run_at', 'TIMESTAMP', 'REQUIRED'), ('chamber', 'STRING', 'REQUIRED'),
              ('source_label', 'STRING', 'NULLABLE'), ('match_rate', 'FLOAT64', 'NULLABLE'), ('matched', 'INT64', 'NULLABLE'),
              ('only_official', 'INT64', 'NULLABLE'), ('only_fmp', 'INT64', 'NULLABLE'),
              ('filing_completeness', 'FLOAT64', 'NULLABLE'), ('target', 'FLOAT64', 'NULLABLE'),
              ('status', 'STRING', 'REQUIRED'), ('error', 'STRING', 'NULLABLE')]
QUEUE_SCHEMA = [('run_id', 'STRING', 'REQUIRED'), ('key', 'STRING', 'REQUIRED'), ('side', 'STRING', 'REQUIRED'),
                ('raw_diff', 'STRING', 'NULLABLE'), ('cause', 'STRING', 'NULLABLE'), ('queued_at', 'TIMESTAMP', 'REQUIRED')]


STORES = {'supabase', 'bigquery'}  # narrowed by --stores


def enabled():
    return os.environ.get('RECON_V2', '').strip().lower() == 'true'


def _soft(where, e):
    line = f'recon_sink {where} failed ({type(e).__name__})'
    print(f'::warning::{line}' if os.environ.get('GITHUB_ACTIONS') else 'WARNING ' + line, flush=True)


def _num(v, cast):
    try:
        return None if v is None else cast(v)
    except (TypeError, ValueError):
        return None


# ── pure helpers ────────────────────────────────────────
FAILED_STATUSES = ('failed', 'error')  # recon.py reports a failed House run as 'error'


def _failed(r):
    return str((r or {}).get('status') or '').strip().lower() in FAILED_STATUSES


def should_alert(r):
    """House only: failed, or match_rate under target. Senate never alerts on the target."""
    if not isinstance(r, dict) or str(r.get('chamber', '')).lower() != 'house':
        return False
    if _failed(r):
        return True
    rate, target = _num(r.get('match_rate'), float), _num(r.get('target'), float)
    return rate is not None and target is not None and rate < target


def alert_text(r):
    from soc_monitor import scrub
    pct = lambda v: 'n/a' if _num(v, float) is None else f'{100 * float(v):.1f}%'
    if _failed(r):
        head = 'House reconciliation run failed'
    else:
        head = f"House trade match rate {pct(r.get('match_rate'))} is under the {pct(r.get('target'))} target"
    body = '\n'.join([
        f'# {head}', '',
        f"- run_id: {scrub(r.get('run_id'), 60)}",
        f"- run_at: {scrub(r.get('run_at'), 40)}",
        f"- matched {_num(r.get('matched'), int)}, only official {_num(r.get('only_official'), int)}, only FMP {_num(r.get('only_fmp'), int)}",
        f"- filing completeness: {pct(r.get('filing_completeness'))}",
        f"- error: {scrub(r.get('error'), 200) or 'none'}", '',
        'Mismatches are in the recon_queue table. Owner decides any fix.'])
    return head, body


def run_row(r):
    row = {k: r.get(k) for k in RUN_FIELDS}
    for k in ('match_rate', 'filing_completeness', 'target'):
        row[k] = _num(row[k], float)
    for k in ('matched', 'only_official', 'only_fmp'):
        row[k] = _num(row[k], int)
    row['run_id'] = str(row['run_id'] or '')
    row['chamber'] = str(row['chamber'] or '').lower()
    row['status'] = 'failed' if _failed(r) else 'ok'
    row['error'] = (str(row['error'])[:300] if row['error'] else None)
    return row


def public_diff(d):
    if not isinstance(d, dict):
        return {}
    out = {}
    for k, v in d.items():
        if k in PUBLIC_FIELDS:
            out[k] = v
        elif isinstance(v, dict) and k in SIDES:  # {"official": {...}, "fmp": {...}}
            out[k] = {kk: vv for kk, vv in v.items() if kk in PUBLIC_FIELDS}
    return out


def queue_rows(mismatches, run_id, now=None):
    at = (now or dt.datetime.now(dt.timezone.utc)).isoformat()
    rows = {}
    for m in mismatches or []:
        if not isinstance(m, dict) or not m.get('key'):
            continue
        side = str(m.get('side') or '').lower()
        rows[(str(m['key']), side)] = {'run_id': str(m.get('run_id') or run_id), 'key': str(m['key'])[:300], 'side': side[:20],
                                       'raw_diff': public_diff(m.get('raw_diff')), 'cause': (str(m['cause'])[:80] if m.get('cause') else None),
                                       'queued_at': at}
    return list(rows.values())


# ── stores (reuse history_load clients and env names) ───
def _supabase():
    import history_load as h
    url, key = os.environ.get('SUPABASE_URL', '').strip(), os.environ.get('SUPABASE_SERVICE_KEY', '').strip()
    return h.Supabase(url, key) if url and key else None


def _bq_append(name, schema, part_field, rows):
    import history_load as h
    client, ds_id = h.bq_dataset()
    if not client or not rows:
        return
    h.bq_ensure(client, ds_id, name, schema, part_field)
    errors = client.insert_rows_json(f'{ds_id}.{name}', rows)
    if errors:
        raise RuntimeError('insert_rows_json returned errors')


# ── public API ──────────────────────────────────────────
def alert(run_result):
    if not enabled():
        return False
    try:
        if not should_alert(run_result):
            return False
        from soc_monitor import gh_api
        token, repo = os.environ.get('GITHUB_TOKEN', ''), os.environ.get('GITHUB_REPOSITORY', '')
        title, body = alert_text(run_result)
        print(f'::warning::{title}' if os.environ.get('GITHUB_ACTIONS') else 'ALERT ' + title, flush=True)
        if not (token and repo):
            return True
        r = gh_api(token, 'GET', f'/repos/{repo}/issues?labels={ALERT_LABEL}&state=open&per_page=5')
        open_issues = [i for i in (r.json() if r.status_code == 200 else []) if 'pull_request' not in i]
        if open_issues:
            n = open_issues[0]['number']
            gh_api(token, 'PATCH', f'/repos/{repo}/issues/{n}', json={'title': title, 'body': body})
        else:
            if gh_api(token, 'GET', f'/repos/{repo}/labels/{ALERT_LABEL}').status_code == 404:
                gh_api(token, 'POST', f'/repos/{repo}/labels', json={'name': ALERT_LABEL, 'color': 'b60205', 'description': 'House reconciliation alerts'})
            gh_api(token, 'POST', f'/repos/{repo}/issues', json={'title': title, 'body': body, 'labels': [ALERT_LABEL, 'soc-monitor']})
        return True
    except Exception as e:
        _soft('alert', e)
        return False


def write_run(run_result):
    if not enabled():
        return False
    ok = True
    try:
        row = run_row(run_result)
    except Exception as e:
        _soft('write_run', e)
        return False
    try:
        sb = _supabase() if 'supabase' in STORES else None
        if sb:
            sb.upsert(RUN_TABLE, [row], 'run_id,chamber')
    except Exception as e:
        ok = False
        _soft('write_run supabase', e)
    try:
        if 'bigquery' in STORES:
            _bq_append(RUN_TABLE, RUN_SCHEMA, 'run_at', [row])
    except Exception as e:
        ok = False
        _soft('write_run bigquery', e)
    return ok


def queue_mismatches(mismatches, run_id):
    if not enabled():
        return False
    ok = True
    try:
        rows = queue_rows(mismatches, run_id)
    except Exception as e:
        _soft('queue_mismatches', e)
        return False
    if not rows:
        return True
    try:
        sb = _supabase() if 'supabase' in STORES else None
        if sb:
            sb.upsert(QUEUE_TABLE, rows, 'run_id,key,side')
    except Exception as e:
        ok = False
        _soft('queue_mismatches supabase', e)
    try:
        bq = [{**r, 'raw_diff': json.dumps(r['raw_diff'], separators=(',', ':'), sort_keys=True)} for r in rows]
        if 'bigquery' in STORES:
            _bq_append(QUEUE_TABLE, QUEUE_SCHEMA, 'queued_at', bq)
    except Exception as e:
        ok = False
        _soft('queue_mismatches bigquery', e)
    return ok


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('--in', dest='path', required=True)
    ap.add_argument('--stores', choices=['all', 'supabase', 'bigquery'], default='all')
    ap.add_argument('--no-alert', action='store_true', help='skip alerts (second pass after Google sign-in)')
    a = ap.parse_args(argv)
    STORES.intersection_update(STORES if a.stores == 'all' else {a.stores})
    if not enabled():
        print('recon_v2 is off; recon_sink did nothing')
        return 0
    try:
        with open(a.path, encoding='utf-8') as fh:
            d = json.load(fh)
    except Exception as e:
        _soft('read input', e)
        return 0
    runs = [r for r in (d.get('runs') or []) if isinstance(r, dict)]
    house = next((r for r in runs if str(r.get('chamber', '')).lower() == 'house'), None)
    for r in runs:
        write_run(r)
        if not a.no_alert:
            alert(r)
    if house is not None:
        queue_mismatches(d.get('mismatches') or [], house.get('run_id'))
    return 0  # fail soft: never fails the job


if __name__ == '__main__':
    sys.exit(main())
