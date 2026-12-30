"""Unit tests for the SOC monitor severity rules. No network. Run: python3 -m unittest scripts/test_soc_monitor.py"""
import copy
import datetime as dt
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import soc_monitor as m  # noqa: E402

NOW = dt.datetime(2026, 10, 30, 13, 15, tzinfo=dt.timezone.utc)
SCRIPT = {"requests": 100, "baseline_daily": 100, "s4xx": 1, "s5xx": 0, "s403": 0, "s429": 0,
          "s429_baseline_daily": 0, "exceptions": 0, "exceptions_baseline_daily": 0}
GOOD = {
    "cloudflare": {"scripts": {"pi-market": SCRIPT}, "cron": {"ticks": 40, "failures": 0, "failure_streak": 0}, "top_errors": []},
    "supabase": {"jobs": {"ok": 30}, "verdicts_today": 30,
                 "budget": {"calls": 10, "tokens": 1000, "calls_cap": 90, "tokens_cap": 180000}},
    "github": {"failed_runs": [], "data_jobs": {"Fetch Congress Trades": "success",
                                                 "Smart money and yields": "success",
                                                 "Private markets (SEC Form D and Form C)": "success"}},
}


def variant(fn):
    d = copy.deepcopy(GOOD)
    fn(d)
    return m.evaluate(d, NOW)


class Rules(unittest.TestCase):
    def test_ok(self):
        self.assertEqual(m.evaluate(GOOD, NOW), (m.OK, []))

    def test_cron_streak_alert_at_5(self):
        self.assertEqual(variant(lambda d: d["cloudflare"]["cron"].update(failure_streak=5, failures=5))[0], m.ALERT)
        self.assertEqual(variant(lambda d: d["cloudflare"]["cron"].update(failure_streak=4, failures=4))[0], m.WARN)

    def test_5xx_alert_over_20(self):
        self.assertEqual(variant(lambda d: d["cloudflare"]["scripts"]["pi-market"].update(s5xx=21))[0], m.ALERT)
        self.assertEqual(variant(lambda d: d["cloudflare"]["scripts"]["pi-market"].update(s5xx=20))[0], m.WARN)
        self.assertEqual(variant(lambda d: d["cloudflare"]["scripts"]["pi-market"].update(s5xx=4))[0], m.OK)

    def test_5xx_summed_across_scripts(self):
        def f(d):
            d["cloudflare"]["scripts"]["pi-a"] = dict(SCRIPT, s5xx=11)
            d["cloudflare"]["scripts"]["pi-b"] = dict(SCRIPT, s5xx=10)
        self.assertEqual(variant(f)[0], m.ALERT)

    def test_zero_verdicts_after_window(self):
        self.assertEqual(variant(lambda d: d["supabase"].update(verdicts_today=0))[0], m.ALERT)
        early = copy.deepcopy(GOOD)
        early["supabase"]["verdicts_today"] = 0
        self.assertEqual(m.evaluate(early, NOW.replace(hour=5))[0], m.OK)

    def test_failed_data_job_alert(self):
        self.assertEqual(variant(lambda d: d["github"]["data_jobs"].update({"Fetch Congress Trades": "failure"}))[0], m.ALERT)

    def test_missing_data_job_warns_only_after_its_hour(self):
        d = copy.deepcopy(GOOD)
        d["github"]["data_jobs"]["Private markets (SEC Form D and Form C)"] = "missing"
        self.assertEqual(m.evaluate(d, NOW)[0], m.WARN)
        self.assertEqual(m.evaluate(d, NOW.replace(hour=10))[0], m.OK)

    def test_insider_backlog_age(self):
        # KAN-118: WARN when the oldest unread Form 4 is over 1 day old, ALERT at 3 days
        at = lambda days: variant(lambda d: d.update(insiders={"waiting": 500, "oldest_age_days": days}))
        self.assertEqual(at(1)[0], m.OK)
        self.assertEqual(at(2)[0], m.WARN)
        self.assertIn("2 days old (500 waiting)", at(2)[1][0][1])
        self.assertEqual(at(3)[0], m.ALERT)
        self.assertEqual(variant(lambda d: d.update(insiders={"waiting": 0, "oldest_age_days": None}))[0], m.OK)
        self.assertEqual(variant(lambda d: d.update(insiders={}))[0], m.OK)

    def test_collect_insiders(self):
        import json, tempfile, datetime as _dt
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tf:
            json.dump({"waiting": 12, "oldest_waiting": "2026-11-13"}, tf)
        try:
            got = m.collect_insiders(_dt.datetime(2026, 11, 16, 14, tzinfo=_dt.timezone.utc), tf.name)
        finally:
            os.unlink(tf.name)
        self.assertEqual(got, {"waiting": 12, "oldest_age_days": 3})
        self.assertEqual(m.collect_insiders(NOW, "/nonexistent.json"), {})

    def test_trades_and_smart_money_judged_separately(self):
        # KAN-116: each workflow has its own status; one failing does not hide or excuse the other
        v = variant(lambda d: d["github"]["data_jobs"].update({"Smart money and yields": "failure"}))
        self.assertEqual(v[0], m.ALERT)
        self.assertTrue(any("Smart money and yields" in t for _, t in v[1]))
        self.assertFalse(any("Fetch Congress Trades" in t for _, t in v[1]))
        self.assertEqual(variant(lambda d: d["github"]["data_jobs"].update({"Smart money and yields": "running"}))[0], m.OK)

    def test_unreadable_data_jobs_skip(self):
        self.assertEqual(variant(lambda d: d["github"].update(data_jobs={}))[0], m.OK)

    def test_budget_80_percent(self):
        self.assertEqual(variant(lambda d: d["supabase"]["budget"].update(calls=72))[0], m.WARN)
        self.assertEqual(variant(lambda d: d["supabase"]["budget"].update(calls=71))[0], m.OK)
        self.assertEqual(variant(lambda d: d["supabase"]["budget"].update(tokens=144000))[0], m.WARN)

    def test_request_spike(self):
        self.assertEqual(variant(lambda d: d["cloudflare"]["scripts"]["pi-market"].update(requests=301))[0], m.WARN)
        self.assertEqual(variant(lambda d: d["cloudflare"]["scripts"]["pi-market"].update(requests=300))[0], m.OK)
        # over 3x but under 200 absolute is not a spike
        self.assertEqual(variant(lambda d: d["cloudflare"]["scripts"]["pi-market"].update(requests=150, baseline_daily=10))[0], m.OK)

    def test_exception_and_429_spikes(self):
        self.assertEqual(variant(lambda d: d["cloudflare"]["scripts"]["pi-market"].update(exceptions=10))[0], m.WARN)
        self.assertEqual(variant(lambda d: d["cloudflare"]["scripts"]["pi-market"].update(exceptions=9))[0], m.OK)
        self.assertEqual(variant(lambda d: d["cloudflare"]["scripts"]["pi-market"].update(s429=10))[0], m.WARN)
        self.assertEqual(variant(lambda d: d["cloudflare"]["scripts"]["pi-market"].update(s429=10, s429_baseline_daily=5))[0], m.OK)

    def test_jobs_and_workflows_warn(self):
        self.assertEqual(variant(lambda d: d["supabase"]["jobs"].update(error=1))[0], m.WARN)
        self.assertEqual(variant(lambda d: d["supabase"]["jobs"].update(pending=2))[0], m.WARN)
        self.assertEqual(variant(lambda d: d["github"].update(failed_runs=[{"name": "Security scans"}]))[0], m.WARN)
        self.assertEqual(variant(lambda d: d["github"].update(dependabot_open=1))[0], m.WARN)

    def test_alert_wins_over_warn(self):
        def f(d):
            d["supabase"]["jobs"]["error"] = 1
            d["supabase"]["verdicts_today"] = 0
        self.assertEqual(variant(f)[0], m.ALERT)


class Scrub(unittest.TestCase):
    def test_scrub(self):
        s = m.scrub('Boom ticker=NVDA ip 10.1.2.3 a@b.com Bearer abc.def body={"x":1} $AAPL ' + "k" * 40)
        for bad in ("NVDA", "10.1.2.3", "a@b.com", "abc.def", "AAPL", "k" * 40):
            self.assertNotIn(bad, s)

    def test_adversarial(self):
        jwt = ".".join(["eyJhbGciOiJIUzI1NiJ9", "eyJyb2xlIjoic2VydmljZSJ9", "abc123DEF456"])  # fake, built at runtime
        s = m.scrub("GET https://abcd.supabase.co/rest/v1/x?apikey=SECRETKEY123 auth " + jwt
                    + " v6 2001:db8::1 path /api/quote/NVDA/history sb_secret_abc123 ghp_abc123", 400)
        for bad in ("SECRETKEY123", "supabase.co", jwt, "eyJ", "2001:db8", "NVDA", "sb_secret", "ghp_"):
            self.assertNotIn(bad, s)

    def test_injection_neutralised(self):
        s = m.scrub("ping @octocat <img src=x> ![a](http://e.co/x.png) [c](u) `x` ::add-mask::foo\n::set-output name=a::b | c", 400)
        for bad in ("@", "<", ">", "[", "]", "!", "`", "|", "::"):
            self.assertNotIn(bad, s)

    def test_truncates(self):
        self.assertEqual(len(m.scrub("x " * 500, 50)), 50)

    def test_report_has_no_em_dash_or_leaks(self):
        with open(os.path.join(os.path.dirname(__file__), "fixtures", "soc_alert.json")) as fh:
            fx = json.load(fh)
        sev, f = m.evaluate(fx["data"], NOW)
        self.assertEqual(sev, m.ALERT)
        r = m.render(fx["data"], sev, f, NOW)
        self.assertNotIn(chr(0x2014), r)
        for bad in ("NVDA", "10.1.2.3", "a@b.com"):
            self.assertNotIn(bad, r)



class Flags(unittest.TestCase):
    def test_unreachable_warns(self):
        sev, f = variant(lambda d: d.__setitem__("flags", {"unreachable": True}))
        self.assertEqual(sev, m.WARN)
        self.assertTrue(any("unreachable" in t for _, t in f))

    def test_off_over_24h_warns_default_off_ok(self):
        old = "2026-10-28T00:00:00Z"
        sev, f = variant(lambda d: d.__setitem__("flags", {"v": 3, "updated": old, "flags": {"broker": False, "recon_v2": False, "maintenance": False}}))
        self.assertEqual([t for _, t in f], ["feature flag broker has been off (not its default) for over 24 h"])
        sev, f = variant(lambda d: d.__setitem__("flags", {"v": 3, "updated": "2026-10-30T10:00:00Z", "flags": {"broker": False}}))
        self.assertEqual(sev, m.OK)

    def test_suggested_flip(self):
        d = copy.deepcopy(GOOD)
        d["supabase"]["budget"]["calls"] = 85
        d["flags"] = {"v": 1, "updated": None, "flags": {"news": True}}
        sev, f = m.evaluate(d, NOW)
        tips = m.suggest_flips(d, f)
        self.assertTrue(tips and tips[0].startswith("consider turning off news"))
        self.assertIn("Suggested flag flips", m.render(d, sev, f, NOW))
        d["flags"]["flags"]["news"] = False
        self.assertEqual(m.suggest_flips(d, f), [])

class Senate(unittest.TestCase):
    def test_missing_senate_alerts(self):
        self.assertEqual(variant(lambda d: d.update(senate={"count": 0, "stale": False, "age_days": 0}))[0], m.ALERT)

    def test_stale_senate_alerts(self):
        self.assertEqual(variant(lambda d: d.update(senate={"count": 1585, "stale": True, "age_days": 8}))[0], m.ALERT)

    def test_fresh_senate_ok(self):
        self.assertEqual(variant(lambda d: d.update(senate={"count": 1585, "stale": False, "age_days": 1}))[0], m.OK)

    def test_meta_supervisor_heartbeat(self):
        self.assertEqual(variant(lambda d: d["github"].update(peer_meta="missing"))[0], m.ALERT)
        self.assertEqual(variant(lambda d: d["github"].update(peer_meta="failure"))[0], m.WARN)
        self.assertEqual(variant(lambda d: d["github"].update(peer_meta="success"))[0], m.OK)
        self.assertEqual(variant(lambda d: d["github"].update(peer_meta="running"))[0], m.OK)

    def test_fmp_match_is_left_to_meta_supervisor(self):
        # Reconciliation moved to meta_supervisor check D, so a low match no longer warns here
        self.assertEqual(variant(lambda d: d.update(senate={"count": 1600, "stale": False, "age_days": 0,
                         "house_check": {"ours_checked": 40, "ours_found_in_fmp": 30, "checked": 40, "matched": 20, "rate": 0.5}}))[0], m.OK)


def _house(source="house", via=None):
    return dict({"source": source}, **({"via": via} if via else {}))


class HouseShortfall(unittest.TestCase):
    """Bug 268: ALERT when fewer official House rows are saved than were read."""

    def _collect(self, content):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "trades.json")
            with open(p, "w") as fh:
                fh.write(content if isinstance(content, str) else json.dumps(content))
            return m.collect_house(p)

    def _sev(self, house):
        return variant(lambda d: d.update(house=house))

    def test_short_alerts_with_counts(self):
        got = self._collect({"house_count": 6729, "trades": [_house()] * 5000})
        self.assertEqual(got, {"saved": 5000, "read": 6729})
        sev, f = self._sev(got)
        self.assertEqual((sev, f), (m.ALERT, [(m.ALERT, "House trades dropped: saved 5000 of 6729 read into trades.json")]))

    def test_one_short_alerts(self):
        self.assertEqual(self._sev({"saved": 6728, "read": 6729})[0], m.ALERT)

    def test_equal_ok(self):
        got = self._collect({"house_count": 6729, "trades": [_house()] * 6729})
        self.assertEqual(self._sev(got), (m.OK, []))

    def test_fmp_filled_and_senate_rows_do_not_hide_a_shortfall(self):
        rows = [_house()] * 2 + [_house(via="fmp")] * 5 + [_house("senate")] * 5
        got = self._collect({"house_count": 3, "trades": rows})
        self.assertEqual(got, {"saved": 2, "read": 3})
        self.assertEqual(self._sev(got)[0], m.ALERT)

    def test_missing_or_bad_file_is_skipped(self):
        self.assertEqual(m.collect_house("/nonexistent.json"), {})
        for content in ("not json", "[]", {"house_count": 3}, {"house_count": 3, "trades": None},
                        {"house_count": 3, "trades": ["x"]}):
            self.assertEqual(self._collect(content), {}, content)
        self.assertEqual(self._sev({}), (m.OK, []))

    def test_missing_house_count_is_skipped(self):
        self.assertEqual(self._collect({"trades": [_house()]}), {})
        self.assertEqual(self._collect({"house_count": "5", "trades": [_house()]}), {})


if __name__ == "__main__":
    unittest.main()
