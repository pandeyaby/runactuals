"""Incremental verify, rate-limit stop, and CI cache."""

from __future__ import annotations

import tempfile
import time
import unittest
from unittest import mock

from runactuals import conventions as c
from runactuals.adapters.github import RateLimited, default_fetch
from runactuals.store import Store
from runactuals.verify import cancelled_only_refutation, verify_runs

from helpers import root, span
from test_github_adapter import FakeGitHub, adapter, ci, run

S = 1_000_000_000


def _claimed_run(store: Store, trace: str, agent: str, sha: str, start: int, end: int):
    store.add_spans([
        root(trace=trace, agent=agent, claimed="succeeded", start=start, end=end),
        span(trace=trace, start=start + 5, **{
            c.RA_CLAIM_KIND: "git_commit",
            c.VCS_REF_HEAD_NAME: "visual-draft",
            c.VCS_REF_HEAD_REVISION: sha,
        }),
    ])


class VerifyIncrementalTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(f"{self.tmp.name}/ra.db")
        self.config = {"agents": [{"name": "bot", "evidence": {
            "adapter": "github_commit_ci", "repo": "o/r", "branch": "visual-draft",
            "workflows": ["CI"], "grace_minutes": 45}}]}

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_idempotent_skip_of_final_evidence(self):
        fake = FakeGitHub(ci={"abc": [ci()]}, on_branch={"abc"})
        _claimed_run(self.store, "t1", "bot", "abc", 1 * S, 2 * S)
        first = verify_runs(self.store, self.config, fetch=fake, now=lambda: 1_800_000_000)
        self.assertEqual([r["status"] for r in first], ["verified"])
        calls_after_first = len(fake.calls)
        second = verify_runs(self.store, self.config, fetch=fake, now=lambda: 1_800_000_000)
        self.assertEqual(second, [])
        self.assertEqual(len(fake.calls), calls_after_first)

    def test_pending_is_rechecked(self):
        fake = FakeGitHub(ci={"abc": [ci(None, "in_progress")]}, on_branch={"abc"})
        _claimed_run(self.store, "t1", "bot", "abc", 1 * S, 2 * S)
        self.assertEqual(verify_runs(self.store, self.config, fetch=fake,
                                     now=lambda: 1_800_000_000)[0]["status"], "pending")
        fake.ci["abc"] = [ci()]
        self.assertEqual(verify_runs(self.store, self.config, fetch=fake,
                                     now=lambda: 1_800_000_000)[0]["status"], "verified")

    def test_limit_bounds_checks(self):
        fake = FakeGitHub(ci={"a": [ci()], "b": [ci(id=2)]}, on_branch={"a", "b"})
        _claimed_run(self.store, "t1", "bot", "a", 1 * S, 2 * S)
        _claimed_run(self.store, "t2", "bot", "b", 3 * S, 4 * S)
        rows = verify_runs(self.store, self.config, fetch=fake, now=lambda: 1_800_000_000, limit=1)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "verified")

    def test_rate_limit_stop_leaves_remaining_pending(self):
        calls = {"n": 0}

        def limited(path):
            calls["n"] += 1
            # First run gets through the commits window lookup, then rate-limits on compare.
            if "/commits?" in path:
                return []
            if "/compare/" in path:
                raise RateLimited(1_900_000_000, "GitHub API rate limit exhausted")
            if "/actions/runs?" in path:
                return {"workflow_runs": [ci()]}
            raise AssertionError(path)

        _claimed_run(self.store, "t1", "bot", "a1", 1 * S, 2 * S)
        _claimed_run(self.store, "t2", "bot", "a2", 3 * S, 4 * S)
        rows = verify_runs(self.store, self.config, fetch=limited, now=lambda: 1_800_000_000)
        self.assertEqual([r["status"] for r in rows], ["pending", "pending"])
        self.assertTrue(all("rate limit" in r["summary"].lower() for r in rows))
        latest = self.store.latest_evidence()
        self.assertEqual(latest["t1"]["github_commit_ci"]["status"], "pending")
        self.assertEqual(latest["t2"]["github_commit_ci"]["status"], "pending")
        # Did not mark them refuted/failed.
        self.assertNotIn(latest["t1"]["github_commit_ci"]["status"], {"refuted", "verified"})


class AnonymousAuthAndCacheTest(unittest.TestCase):
    def test_anonymous_auth_header_absent(self):
        captured = {}

        class FakeResp:
            headers = {"X-RateLimit-Remaining": "59", "X-RateLimit-Reset": "1900000000"}

            def read(self):
                return b'{"ok":true}'

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_urlopen(req, timeout=20):
            captured["headers"] = dict(req.header_items())
            return FakeResp()

        with mock.patch.dict("os.environ", {"GITHUB_TOKEN": "should-not-be-used"}, clear=False):
            with mock.patch("urllib.request.urlopen", fake_urlopen):
                body = default_fetch("https://api.github.com", anonymous=True)("/rate_limit")
        self.assertEqual(body, {"ok": True})
        header_names = {k.lower() for k in captured["headers"]}
        self.assertNotIn("authorization", header_names)

    def test_token_auth_sends_authorization(self):
        captured = {}

        class FakeResp:
            headers = {"X-RateLimit-Remaining": "4999", "X-RateLimit-Reset": "1900000000"}

            def read(self):
                return b'{}'

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_urlopen(req, timeout=20):
            captured["headers"] = {k.lower(): v for k, v in req.header_items()}
            return FakeResp()

        with mock.patch.dict("os.environ", {"GITHUB_TOKEN": "tok"}, clear=False):
            with mock.patch("urllib.request.urlopen", fake_urlopen):
                default_fetch("https://api.github.com", anonymous=False)("/user")
        self.assertEqual(captured["headers"].get("authorization"), "Bearer tok")

    def test_ci_cache_hit_for_repeated_sha(self):
        fake = FakeGitHub(ci={"same": [ci()]}, on_branch={"same"})
        a = adapter(fake, message_regex=None)
        e1 = a.check(run("succeeded", sha="same"))
        e2 = a.check(run("succeeded", sha="same"))
        self.assertEqual((e1.status, e2.status), ("verified", "verified"))
        ci_calls = [c for c in fake.calls if "/actions/runs?" in c]
        self.assertEqual(len(ci_calls), 1)

    def test_rate_limit_remaining_zero_exhausts_next_call(self):
        class FakeResp:
            headers = {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1900000000"}

            def read(self):
                return b'{"workflow_runs":[]}'

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        with mock.patch("urllib.request.urlopen", lambda req, timeout=20: FakeResp()):
            fetch = default_fetch("https://api.github.com", anonymous=True)
            self.assertEqual(fetch("/repos/o/r/actions/runs?head_sha=x"), {"workflow_runs": []})
            with self.assertRaises(RateLimited) as cm:
                fetch("/repos/o/r/actions/runs?head_sha=y")
            self.assertEqual(cm.exception.reset_at, 1_900_000_000.0)

    def test_secondary_rate_limit_403_with_retry_after(self):
        import io
        import urllib.error

        class FakeErr(urllib.error.HTTPError):
            def __init__(self):
                # Secondary limits often send both Retry-After and X-RateLimit-Reset;
                # the secondary wait (Retry-After) must win over the primary reset.
                super().__init__(
                    "https://api.github.com/x", 403, "Forbidden",
                    {"Retry-After": "30", "X-RateLimit-Remaining": "40",
                     "X-RateLimit-Reset": "9999999999"},
                    io.BytesIO(b'{"message":"You have exceeded a secondary rate limit"}'))

        before = time.time()
        with mock.patch("urllib.request.urlopen", side_effect=FakeErr()):
            fetch = default_fetch("https://api.github.com", anonymous=True)
            with self.assertRaises(RateLimited) as cm:
                fetch("/repos/o/r/commits?sha=main")
            self.assertLess(cm.exception.reset_at, before + 60)
            self.assertNotEqual(cm.exception.reset_at, 9_999_999_999.0)
            with self.assertRaises(RateLimited):
                fetch("/repos/o/r/commits?sha=main")  # exhausted; no further HTTP


class ClaimsOnlyRateLimitTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(f"{self.tmp.name}/ra.db")
        self.config = {"agents": [{"name": "bot", "evidence": {
            "adapter": "github_commit_ci", "repo": "o/r", "branch": "visual-draft",
            "workflows": ["CI"], "grace_minutes": 0, "claims_only": True}}]}

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_rate_limit_does_not_pending_claims_only_skips(self):
        # One run with a claim (will hit rate limit), one without (must not get pending).
        _claimed_run(self.store, "with", "bot", "a1", 1 * S, 2 * S)
        self.store.add_spans([root(trace="skip", agent="bot", claimed="succeeded",
                                   start=3 * S, end=4 * S)])

        def limited(path):
            if "/commits?" in path:
                return []
            if "/compare/" in path:
                raise RateLimited(1_900_000_000, "GitHub API rate limit exhausted")
            raise AssertionError(path)

        rows = verify_runs(self.store, self.config, fetch=limited, now=lambda: 1_800_000_000)
        self.assertEqual([r["trace_id"] for r in rows], ["with"])
        self.assertEqual(rows[0]["status"], "pending")
        latest = self.store.latest_evidence()
        self.assertIn("with", latest)
        self.assertNotIn("skip", latest)

    def test_claims_only_off_config_branch_claim_is_not_skipped(self):
        # Claim on main while evidence branch is visual-draft must still be checked.
        self.store.add_spans([
            root(trace="mainclaim", agent="bot", claimed="succeeded", start=1 * S, end=2 * S),
            span(trace="mainclaim", start=1 * S + 5, **{
                c.RA_CLAIM_KIND: "git_commit",
                c.VCS_REF_HEAD_NAME: "main",
                c.VCS_REF_HEAD_REVISION: "2b2a0758",
            }),
        ])
        fake = FakeGitHub(ci={"2b2a0758": [ci("success", name="CI")]}, on_branch={"2b2a0758"})
        rows = verify_runs(self.store, self.config, fetch=fake, now=lambda: 1_800_000_000)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["trace_id"], "mainclaim")
        self.assertEqual(rows[0]["status"], "verified")


class CancelledRecheckTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(f"{self.tmp.name}/ra.db")
        self.config = {"agents": [{"name": "bot", "evidence": {
            "adapter": "github_commit_ci", "repo": "o/r", "branch": "visual-draft",
            "workflows": ["validate"], "grace_minutes": 45}}]}

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_cancelled_only_refutation_helper(self):
        self.assertTrue(cancelled_only_refutation({
            "status": "refuted",
            "summary": "commit c1 on visual-draft; CI validate cancelled (run 1)",
            "details": {"ci": [{"status": "completed", "conclusion": "cancelled"}]},
        }))
        self.assertFalse(cancelled_only_refutation({
            "status": "refuted",
            "summary": "CI validate failure (run 1)",
            "details": {"ci": [{"status": "completed", "conclusion": "failure"}]},
        }))
        self.assertTrue(cancelled_only_refutation({
            "status": "refuted",
            "summary": "commit x on visual-draft; CI validate cancelled (run 9)",
            "details": {},
        }))
        # Older adapter: cancelled counted as bad even when a sibling workflow was green.
        self.assertTrue(cancelled_only_refutation({
            "status": "refuted",
            "summary": "CI Nightly cancelled (run 2)",
            "details": {"ci": [
                {"status": "completed", "conclusion": "success", "name": "CI"},
                {"status": "completed", "conclusion": "cancelled", "name": "Nightly"},
            ]},
        }))
        # Cancelled mixed with a real failure must stay final.
        self.assertFalse(cancelled_only_refutation({
            "status": "refuted",
            "summary": "CI Nightly cancelled (run 2)",
            "details": {"ci": [
                {"status": "completed", "conclusion": "failure", "name": "CI"},
                {"status": "completed", "conclusion": "cancelled", "name": "Nightly"},
            ]},
        }))

    def test_stale_cancelled_refutation_is_rechecked_without_flag(self):
        _claimed_run(self.store, "t1", "bot", "c1", 1 * S, 2 * S)
        self.store.add_evidence(
            "t1", "github_commit_ci", "refuted",
            "commit c1 on visual-draft; CI validate cancelled (run 48080493286)",
            "u/48080493286",
            {"ci": [{"id": 48080493286, "name": "validate", "status": "completed",
                     "conclusion": "cancelled"}]})
        # Without --recheck, a normal failure stays skipped...
        self.store.add_spans([root(trace="fail", agent="bot", claimed="succeeded",
                                   start=3 * S, end=4 * S)])
        self.store.add_evidence(
            "fail", "github_commit_ci", "refuted",
            "CI validate failure (run 2)", "",
            {"ci": [{"id": 2, "name": "validate", "status": "completed", "conclusion": "failure"}]})

        fake = FakeGitHub(ci={"c1": [ci("cancelled", name="validate", id=48080493286)]},
                          on_branch={"c1"})
        rows = verify_runs(self.store, self.config, fetch=fake, now=lambda: 1_800_000_000)
        self.assertEqual([r["trace_id"] for r in rows], ["t1"])
        self.assertEqual(rows[0]["status"], "unknown")
        latest = self.store.latest_evidence()
        self.assertEqual(latest["t1"]["github_commit_ci"]["status"], "unknown")
        self.assertEqual(latest["fail"]["github_commit_ci"]["status"], "refuted")


if __name__ == "__main__":
    unittest.main()
