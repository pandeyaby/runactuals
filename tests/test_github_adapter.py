import unittest
import urllib.error

from runactuals import conventions as c
from runactuals.adapters import build_adapter
from runactuals.model import group_runs

from helpers import root, span

S = 1_000_000_000
START, END = 1_800_000_000 * S, (1_800_000_000 + 1260) * S  # a 21-minute run


class FakeGitHub:
    def __init__(self, commits=(), ci=None, on_branch=(), resolve=None):
        self.commits, self.ci, self.on_branch, self.calls = list(commits), ci or {}, set(on_branch), []
        self.resolve = resolve or {}

    def __call__(self, path):
        self.calls.append(path)
        if "/commits?" in path:
            return self.commits
        if "/compare/" in path:
            return {"status": "behind" if path.rsplit("...", 1)[1] in self.on_branch else "diverged"}
        if "/actions/runs?" in path:
            sha = path.split("head_sha=")[1].split("&")[0]
            return {"workflow_runs": self.ci.get(sha, [])}
        if "/commits/" in path:
            short = path.rsplit("/", 1)[1]
            return {"sha": self.resolve.get(short, short)}
        raise AssertionError(path)


def commit(sha, msg="lesson: Telescopes"):
    return {"sha": sha, "commit": {"message": msg}}


def ci(conclusion="success", status="completed", name="CI", id=44166327238):
    return {"id": id, "name": name, "status": status, "conclusion": conclusion, "html_url": f"u/{id}"}


def adapter(fake, now_s=1_800_000_000 + 4 * 3600, **kw):
    spec = {"adapter": "github_commit_ci", "repo": "o/r", "branch": "visual-draft",
            "message_regex": "^lesson: ", "grace_minutes": 45, **kw}
    return build_adapter(spec, fetch=fake, now=lambda: now_s)


def run(claimed="interrupted", sha=None, branch="visual-draft"):
    spans = [root(claimed=claimed, start=START, end=END)]
    if sha:
        spans.append(span(start=START + 5, **{c.RA_CLAIM_KIND: "git_commit",
                                              c.VCS_REF_HEAD_NAME: branch,
                                              c.VCS_REF_HEAD_REVISION: sha}))
    return group_runs(spans)[0]


class GitHubCommitCITest(unittest.TestCase):
    def test_interrupted_run_that_pushed_with_green_ci_is_verified(self):
        fake = FakeGitHub([commit("abc123")], {"abc123": [ci()]})
        e = adapter(fake).check(run("interrupted"))
        self.assertEqual(e.status, "verified")
        self.assertEqual(e.details["sha"], "abc123")
        self.assertIn("44166327238", e.summary)
        self.assertIn("since=", fake.calls[0])

    def test_message_regex_skips_unrelated_commits(self):
        fake = FakeGitHub([commit("x1", "chore: bump"), commit("abc", "lesson: K-Pg")],
                          {"abc": [ci()]})
        self.assertEqual(adapter(fake).check(run()).details["sha"], "abc")

    def test_claimed_sha_must_be_on_branch(self):
        fake = FakeGitHub(ci={"dead": [ci()]})
        e = adapter(fake).check(run("succeeded", sha="dead"))
        self.assertEqual(e.status, "refuted")
        self.assertIn("not on visual-draft", e.summary)

    def test_claimed_sha_with_failed_ci_is_refuted(self):
        fake = FakeGitHub(ci={"d1": [ci("failure")]}, on_branch={"d1"})
        self.assertEqual(adapter(fake).check(run("succeeded", sha="d1")).status, "refuted")

    def test_ci_running_is_pending(self):
        fake = FakeGitHub([commit("a")], {"a": [ci(None, "in_progress")]})
        self.assertEqual(adapter(fake).check(run()).status, "pending")

    def test_workflow_filter(self):
        fake = FakeGitHub([commit("a")], {"a": [ci(), ci("failure", name="Nightly", id=2)]})
        self.assertEqual(adapter(fake, workflows=["CI"]).check(run()).status, "verified")
        self.assertEqual(adapter(fake).check(run()).status, "refuted")

    def test_no_commit_is_pending_inside_grace_then_refuted(self):
        fake = FakeGitHub()
        inside = adapter(fake, now_s=1_800_000_000 + 1260 + 600).check(run())
        after = adapter(fake).check(run())
        self.assertEqual((inside.status, after.status), ("pending", "refuted"))

    def test_network_error_is_unknown_not_a_crash(self):
        def boom(path):
            raise urllib.error.URLError("offline")
        self.assertEqual(adapter(boom).check(run()).status, "unknown")

    def test_ci_found_on_the_pushed_head_when_lesson_commits_have_none(self):
        # Real why-next shape: three lessons + vectors + queue note pushed together;
        # Actions only ran on the pushed head (the queue note).
        window = [commit("tip", "Queue: age-mix note"), commit("vec", "Guide: embed vectors"),
                  commit("l3", "lesson: c"), commit("l2", "lesson: b"), commit("l1", "lesson: a")]
        fake = FakeGitHub(window, {"tip": [ci(id=44208356938)]})
        e = adapter(fake).check(run())
        self.assertEqual(e.status, "verified")
        self.assertEqual((e.details["sha"], e.details["ci_sha"]), ("l3", "tip"))
        self.assertEqual(len(e.details["matched"]), 3)
        self.assertIn("via pushed head tip", e.summary)

    def test_later_push_failing_ci_refutes(self):
        window = [commit("tip", "Queue: note"), commit("l1", "lesson: a")]
        fake = FakeGitHub(window, {"tip": [ci("failure")]})
        self.assertEqual(adapter(fake).check(run()).status, "refuted")

    def test_newest_green_push_in_the_window_is_the_final_state(self):
        # The lesson commit had its own green push; a later vectors push is the final state.
        window = [commit("vec", "Guide: vectors"), commit("l1", "lesson: a")]
        fake = FakeGitHub(window, {"l1": [ci(id=1)], "vec": [ci(id=2)]})
        e = adapter(fake).check(run())
        self.assertEqual((e.status, e.details["ci_sha"]), ("verified", "vec"))
        fake = FakeGitHub(window, {"l1": [ci(id=1)], "vec": [ci("failure", id=2)]})
        self.assertEqual(adapter(fake).check(run()).status, "refuted")

    def test_latest_attempt_of_a_workflow_wins(self):
        rerun = dict(ci("success", id=2), workflow_id=7)
        first = dict(ci("failure", id=1), workflow_id=7)
        fake = FakeGitHub([commit("a")], {"a": [first, rerun]})
        self.assertEqual(adapter(fake).check(run()).status, "verified")

    def test_unknown_adapter_name(self):
        with self.assertRaises(ValueError):
            build_adapter({"adapter": "nope"})

    def test_unknown_auth_rejected(self):
        with self.assertRaises(ValueError):
            build_adapter({"adapter": "github_commit_ci", "repo": "o/r", "branch": "main",
                           "auth": "pat"})

    def test_auth_none_uses_anonymous_fetch(self):
        a = build_adapter({"adapter": "github_commit_ci", "repo": "o/r", "branch": "main",
                           "auth": "none", "fetch": FakeGitHub()})
        self.assertIsNotNone(a)

    def test_abbreviated_claimed_sha_is_resolved_for_ci(self):
        full = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
        fake = FakeGitHub(ci={full: [ci()]}, on_branch={"deadbeef"}, resolve={"deadbeef": full})
        e = adapter(fake, message_regex=None).check(run("succeeded", sha="deadbeef"))
        self.assertEqual(e.status, "verified")
        self.assertEqual(e.details["sha"], full)
        self.assertTrue(any("/commits/deadbeef" in p for p in fake.calls))
        self.assertTrue(any(f"head_sha={full}" in p for p in fake.calls))

    def test_cancelled_ci_is_unknown_not_refuted(self):
        # Live shape: validate run 48080493286 / 47843527902 concluded cancelled.
        fake = FakeGitHub(ci={"c1": [ci("cancelled", name="validate", id=48080493286)]},
                          on_branch={"c1"})
        e = adapter(fake, workflows=["validate"], message_regex=None).check(
            run("succeeded", sha="c1"))
        self.assertEqual(e.status, "unknown")
        self.assertIn("cancelled", e.summary)
        self.assertIn("inconclusive", e.summary)
        self.assertEqual(e.details["ci"][0]["conclusion"], "cancelled")

    def test_cancelled_then_later_success_is_verified(self):
        first = dict(ci("cancelled", name="validate", id=1), workflow_id=7)
        later = dict(ci("success", name="validate", id=99), workflow_id=7)
        fake = FakeGitHub(ci={"c2": [first, later]}, on_branch={"c2"})
        e = adapter(fake, workflows=["validate"], message_regex=None).check(
            run("succeeded", sha="c2"))
        self.assertEqual(e.status, "verified")
        self.assertIn("99", e.summary)

    def test_cancelled_then_later_failure_is_still_refuted(self):
        first = dict(ci("cancelled", name="validate", id=1), workflow_id=7)
        later = dict(ci("failure", name="validate", id=99), workflow_id=7)
        fake = FakeGitHub(ci={"c3": [first, later]}, on_branch={"c3"})
        e = adapter(fake, workflows=["validate"], message_regex=None).check(
            run("succeeded", sha="c3"))
        self.assertEqual(e.status, "refuted")
        self.assertIn("failure", e.summary)

    def test_real_ci_failure_still_refuted(self):
        fake = FakeGitHub(ci={"f1": [ci("failure", name="validate", id=2)]}, on_branch={"f1"})
        e = adapter(fake, workflows=["validate"], message_regex=None).check(
            run("succeeded", sha="f1"))
        self.assertEqual(e.status, "refuted")
        self.assertIn("failure", e.summary)

    def test_claims_only_checks_claimed_branch_not_silent_skip(self):
        # Live shape: lesson-builder-eval claimed commits on main while config
        # branch was visual-draft — must produce evidence, not skip.
        sha = "2b2a0758ecaa55d4ef5aa175ac7f31d94e8e9f10"
        fake = FakeGitHub(ci={sha: [ci("success", name="validate", id=3)]}, on_branch={sha})
        a = adapter(fake, workflows=["validate"], message_regex=None, claims_only=True)
        e = a.check(run("succeeded", sha=sha, branch="main"))
        self.assertIsNotNone(e)
        self.assertEqual(e.status, "verified")
        self.assertEqual(e.details["branch"], "main")
        self.assertEqual(e.details["configured_branch"], "visual-draft")
        self.assertTrue(any("/compare/main..." in p for p in fake.calls))

    def test_claims_only_off_branch_missing_commit_is_refuted_with_reason(self):
        fake = FakeGitHub()  # compare -> diverged
        a = adapter(fake, workflows=["validate"], message_regex=None, claims_only=True)
        e = a.check(run("succeeded", sha="deadbeef", branch="main"))
        self.assertEqual(e.status, "refuted")
        self.assertIn("not on main", e.summary)
        self.assertEqual(e.details["branch"], "main")


if __name__ == "__main__":
    unittest.main()
