"""Dry run of the House reconciliation (KAN-55): House trades.json plus FMP only.

Writes only recon_report.json (and the FMP cache). No Supabase, BigQuery or trades.json writes.
Never contacts the Senate site. Prints the House match rate against the target (99% unless RECON_TARGET is set).
Usage: python3 scripts/recon_dryrun.py --trades trades.json [--fmp-cache .fmp_cache] [--out recon_report.json] [--fmp-saved house_fmp_last.json]
"""
import argparse, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import recon  # noqa: E402

if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--trades', '--house', dest='house', required=True)
    ap.add_argument('--fmp-cache', default='.fmp_cache')
    ap.add_argument('--out', default='recon_report.json')
    ap.add_argument('--fmp-saved', default='house_fmp_last.json', help='saved FMP House rows; used when the file exists')
    a = ap.parse_args()
    if os.path.abspath(a.out) == os.path.abspath(a.house):
        sys.exit('--out must not be the trades file')
    args = ['--trades', a.house, '--fmp-cache', a.fmp_cache, '--out', a.out]
    if a.fmp_saved and os.path.exists(a.fmp_saved):
        args += ['--fmp-saved', a.fmp_saved]
    rep = recon.main(args)
    h = next(r for r in rep['runs'] if r['chamber'] == 'house')
    if h['match_rate'] is None:
        print(f"House match rate: none ({h['status']})")
        sys.exit(1 if h['status'] == 'error' else 0)
    print(f"House match rate {h['match_rate']:.1%} vs target {h.get('target', 0.99):.0%}: {'met' if h['match_rate'] >= h.get('target', 0.99) else 'below'}"
          f" (filings posted {h['period'][0]} to {h['period'][1]}, {h['matched']} matched of "
          f"{h['matched'] + h['only_official'] + h['only_fmp']}); FMP filing coverage {h.get('filing_coverage_fmp')}")
