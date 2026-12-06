"""Dry run of the House reconciliation (KAN-55): House trades.json plus FMP only.

Writes only recon_report.json (and the FMP cache). No Supabase, BigQuery or trades.json writes.
Never contacts the Senate site. Prints the House match rate against the 95% target.
Usage: python3 scripts/recon_dryrun.py --trades trades.json [--fmp-cache .fmp_cache] [--out recon_report.json]
"""
import argparse, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import recon  # noqa: E402

if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--trades', '--house', dest='house', required=True)
    ap.add_argument('--fmp-cache', default='.fmp_cache')
    ap.add_argument('--out', default='recon_report.json')
    a = ap.parse_args()
    if os.path.abspath(a.out) == os.path.abspath(a.house):
        sys.exit('--out must not be the trades file')
    rep = recon.main(['--trades', a.house, '--fmp-cache', a.fmp_cache, '--out', a.out])
    h = next(r for r in rep['runs'] if r['chamber'] == 'house')
    if h['match_rate'] is None:
        print(f"House match rate: none ({h['status']})")
        sys.exit(1 if h['status'] == 'error' else 0)
    print(f"House match rate {h['match_rate']:.1%} vs target 95%: {'met' if h['match_rate'] >= 0.95 else 'below'}"
          f" (filings posted {h['period'][0]} to {h['period'][1]}, {h['matched']} matched of "
          f"{h['matched'] + h['only_official'] + h['only_fmp']})")
