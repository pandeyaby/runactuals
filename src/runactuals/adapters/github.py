"""Evidence: a commit landed on a branch, and its GitHub Actions runs are green.

Works whether or not the run reported a SHA. If the run claimed a revision
(``vcs.ref.head.revision`` on a ``runactuals.claim`` span) that SHA is checked.
If it did not (the common case when a run is killed mid-way), the adapter looks
for a commit on the branch inside the run's time window, optionally matching a
message regex. That is exactly how a run marked "failed" gets caught having
actually shipped.

Auth options (``auth`` in the evidence config):

- ``"token"`` (default): send ``Authorization: Bearer $GITHUB_TOKEN`` when set.
- ``"gh"``: fetch through the GitHub CLI so the token stays inside ``gh``.
- ``"none"``: anonymous GitHub REST (public repos only). Never sends an
  Authorization header, even if ``GITHUB_TOKEN`` is set. Anonymous use is
  limited to 60 requests/hour; the fetcher reads ``X-RateLimit-Remaining`` /
  ``X-RateLimit-Reset`` and raises ``RateLimited`` when exhausted so verify can
  stop cleanly and leave remaining runs ``pending``.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Callable

from .. import conventions as c
from .base import Evidence

OK_CONCLUSIONS = {"success", "skipped", "neutral"}
# Cancelled is not success and not failure: a later rerun of the same workflow may
# still decide the claim. With no decisive later attempt, treat as inconclusive.
INCONCLUSIVE_CONCLUSIONS = {"cancelled"}
AUTH_OPTIONS = ("token", "gh", "none")

Fetch = Callable[[str], object]


class RateLimited(Exception):
    """GitHub API primary rate limit exhausted; stop and leave runs pending."""

    def __init__(self, reset_at: float | None = None, message: str = "GitHub API rate limit exhausted"):
        self.reset_at = reset_at
        super().__init__(message)

    def summary(self) -> str:
        if self.reset_at:
            when = datetime.fromtimestamp(self.reset_at, tz=timezone.utc).strftime("%H:%M:%SZ")
            return f"{self.args[0]}; retry after {when}"
        return self.args[0]


def _iso(ns: int) -> str:
    return datetime.fromtimestamp(ns / 1e9, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _rate_headers(headers) -> tuple[int | None, float | None]:
    remaining = headers.get("X-RateLimit-Remaining")
    reset = headers.get("X-RateLimit-Reset")
    rem = int(remaining) if remaining is not None and str(remaining).isdigit() else None
    rst = float(reset) if reset is not None and str(reset).replace(".", "", 1).isdigit() else None
    return rem, rst


def default_fetch(api: str, token_env: str = "GITHUB_TOKEN", anonymous: bool = False) -> Fetch:
    """HTTP fetch against the GitHub REST API.

    When ``anonymous`` is true (``auth = "none"``), no Authorization header is
    sent. Anonymous use is limited to 60 requests/hour.
    """
    state = {"exhausted": False, "reset_at": None}

    def fetch(path: str):
        if state["exhausted"]:
            raise RateLimited(state["reset_at"])
        req = urllib.request.Request(api.rstrip("/") + path, headers={
            "Accept": "application/vnd.github+json", "User-Agent": "runactuals",
            "X-GitHub-Api-Version": "2022-11-28"})
        if not anonymous:
            token = os.environ.get(token_env)
            if token:
                req.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                remaining, reset_at = _rate_headers(resp.headers)
                body = json.loads(resp.read())
                if reset_at is not None:
                    state["reset_at"] = reset_at
                if remaining is not None and remaining <= 0:
                    state["exhausted"] = True
                return body
        except urllib.error.HTTPError as exc:
            remaining, reset_at = _rate_headers(exc.headers)
            retry_after = exc.headers.get("Retry-After")
            # Prefer Retry-After when present (secondary limits send both headers;
            # the secondary wait is the one that matters). Else use primary reset.
            resets = []
            if retry_after is not None and str(retry_after).replace(".", "", 1).isdigit():
                resets.append(time.time() + float(retry_after))
            if reset_at is not None:
                resets.append(reset_at)
            if resets:
                state["reset_at"] = min(resets)
            body = ""
            try:
                body = (exc.read() or b"").decode("utf-8", "replace")[:500].lower()
            except Exception:
                pass
            # Primary limit: 403/429 with Remaining=0. Secondary: 403 + Retry-After
            # (or a "rate limit" body) even when Remaining is still > 0.
            limited = (
                exc.code == 429
                or (exc.code == 403 and (
                    remaining == 0 or retry_after is not None or "rate limit" in body))
            )
            if limited:
                state["exhausted"] = True
                raise RateLimited(state["reset_at"]) from exc
            raise
    return fetch


def gh_cli_fetch(api: str = "https://api.github.com") -> Fetch:
    """Fetch through the GitHub CLI, so the token stays inside `gh` (auth = "gh")."""
    host = urllib.parse.urlparse(api).hostname or "api.github.com"
    hostname = "github.com" if host == "api.github.com" else host

    def fetch(path: str):
        out = subprocess.run(["gh", "api", "--hostname", hostname, path.lstrip("/")],
                             capture_output=True, text=True, timeout=60)
        if out.returncode != 0:
            raise OSError(f"gh api {path.split('?')[0]} failed: {out.stderr.strip()[:200]}")
        return json.loads(out.stdout or "null")
    return fetch


class GitHubCommitCI:
    name = "github_commit_ci"

    def __init__(self, repo: str, branch: str, message_regex: str | None = None,
                 workflows: list[str] | None = None, grace_minutes: float = 30,
                 api: str = "https://api.github.com", token_env: str = "GITHUB_TOKEN",
                 auth: str = "token", fetch: Fetch | None = None, now: Callable[[], float] = time.time,
                 claims_only: bool = False):
        self.repo, self.branch = repo, branch
        self.message_re = re.compile(message_regex) if message_regex else None
        self.workflows = set(workflows or [])
        self.grace_ns = int(grace_minutes * 60e9)
        if fetch is None:
            if auth == "gh":
                fetch = gh_cli_fetch(api)
            elif auth == "none":
                # Anonymous GitHub REST: public repos only, 60 requests/hour.
                fetch = default_fetch(api, token_env, anonymous=True)
            elif auth == "token":
                fetch = default_fetch(api, token_env, anonymous=False)
            else:
                raise ValueError(f"unknown auth {auth!r}; use one of {list(AUTH_OPTIONS)}")
        self.fetch = fetch
        self.now = now
        # For agents whose normal output is not a commit (evals, indexers): only check runs
        # that claim one, instead of refuting every run with no commit in its window.
        self.claims_only = claims_only
        # commit SHA -> CI workflow runs; shared across checks in one verify pass.
        self._ci_cache: dict[str, list[dict]] = {}
        self._sha_cache: dict[str, str] = {}

    # -- helpers
    def _has_commit_claim(self, run) -> bool:
        return any(s["attributes"].get(c.VCS_REF_HEAD_REVISION) for s in run.claims)

    def _claim(self, run) -> tuple[str, str] | None:
        """Return ``(sha, branch)`` for a git commit claim.

        Prefers a claim on the configured branch. Otherwise uses the first claim's
        own branch so ``claims_only`` runs are never silently skipped when they
        named a different branch (e.g. ``main`` instead of ``visual-draft``).
        """
        fallback: tuple[str, str] | None = None
        for s in run.claims:
            a = s["attributes"]
            rev = a.get(c.VCS_REF_HEAD_REVISION)
            if not rev:
                continue
            branch = str(a.get(c.VCS_REF_HEAD_NAME) or self.branch)
            pair = (str(rev), branch)
            if branch == self.branch:
                return pair
            if fallback is None:
                fallback = pair
        return fallback

    def _resolve_sha(self, sha: str) -> str:
        """Expand an abbreviated SHA; Actions ``head_sha`` needs the full 40 chars."""
        if len(sha) >= 40:
            return sha
        if sha in self._sha_cache:
            return self._sha_cache[sha]
        data = self.fetch(f"/repos/{self.repo}/commits/{urllib.parse.quote(sha)}") or {}
        full = str(data.get("sha") or sha)
        self._sha_cache[sha] = full
        return full

    def _window_commits(self, run, branch: str | None = None) -> list[dict]:
        """Commits on the branch during the run plus grace, newest first."""
        branch = branch or self.branch
        q = urllib.parse.urlencode({"sha": branch, "since": _iso(run.start_ns),
                                    "until": _iso(run.end_ns + self.grace_ns), "per_page": 100})
        return list(self.fetch(f"/repos/{self.repo}/commits?{q}") or [])

    def _matches(self, cm: dict) -> bool:
        msg = (cm.get("commit") or {}).get("message", "")
        return not self.message_re or bool(self.message_re.search(msg))

    def _on_branch(self, sha: str, branch: str | None = None) -> bool:
        branch = branch or self.branch
        cmp = self.fetch(f"/repos/{self.repo}/compare/{urllib.parse.quote(branch)}...{sha}") or {}
        return cmp.get("status") in ("identical", "behind")

    def _ci(self, sha: str) -> list[dict]:
        """Latest attempt of each (filtered) workflow that ran on this exact commit."""
        sha = self._resolve_sha(sha)
        if sha in self._ci_cache:
            return self._ci_cache[sha]
        data = self.fetch(f"/repos/{self.repo}/actions/runs?head_sha={sha}&per_page=100") or {}
        latest: dict[str, dict] = {}
        for r in data.get("workflow_runs", []):
            if self.workflows and r.get("name") not in self.workflows:
                continue
            key = str(r.get("workflow_id") or r.get("name"))
            if key not in latest or (r.get("id") or 0) > (latest[key].get("id") or 0):
                latest[key] = r
        runs = list(latest.values())
        self._ci_cache[sha] = runs
        return runs

    def _ci_for(self, sha: str, window: list[dict]) -> tuple[str, list[dict]]:
        """CI for the run's final state, which includes ``sha``.

        GitHub Actions runs on the pushed head, not on every commit in a push. When an
        agent pushes three lessons and a vectors commit at once, only the last one has a
        workflow run, and a later push in the same run (vectors, queue notes) can still
        break the build. So use the newest commit in the window at or after ``sha`` that
        has CI, falling back to ``sha`` itself.
        """
        shas = [cm["sha"] for cm in window]
        later = shas[:shas.index(sha)] if sha in shas else []  # newest first
        for candidate in later + [sha]:
            ci = self._ci(candidate)
            if ci:
                return candidate, ci
        return sha, []

    def applies(self, run) -> bool:
        """True when this adapter has something to check for ``run`` (no API calls)."""
        # Any commit claim counts, including one naming a branch other than config.
        if self.claims_only and not self._has_commit_claim(run):
            return False
        return True

    # -- the check
    def check(self, run) -> Evidence | None:
        if not self.applies(run):
            return None
        try:
            return self._check(run)
        except RateLimited:
            raise  # verify_runs stops and leaves remaining runs pending
        except (urllib.error.URLError, OSError, ValueError) as exc:
            return Evidence(self.name, "unknown", f"GitHub lookup failed: {type(exc).__name__}",
                            details={"error": str(exc)[:200]})

    def _check(self, run) -> Evidence:
        window_closed = self.now() * 1e9 > run.end_ns + self.grace_ns
        claim = self._claim(run)
        source = "claimed"
        check_branch = self.branch
        if claim:
            sha, check_branch = claim
            window = self._window_commits(run, branch=check_branch)
            matched = [cm for cm in window if self._matches(cm)]
            if not self._on_branch(sha, branch=check_branch):
                return Evidence(self.name, "refuted",
                                f"claimed commit {sha[:8]} is not on {check_branch}",
                                details={"sha": sha, "source": source, "branch": check_branch,
                                         "configured_branch": self.branch})
            sha = self._resolve_sha(sha)
        else:
            source = "found in run window"
            window = self._window_commits(run)
            matched = [cm for cm in window if self._matches(cm)]
            if not matched:
                status = "refuted" if window_closed else "pending"
                return Evidence(self.name, status,
                                f"no matching commit on {self.branch} during the run",
                                details={"source": source, "window_commits": len(window),
                                         "branch": self.branch})
            sha = matched[0]["sha"]
        ci_sha, ci = self._ci_for(sha, window)
        n = len(matched)
        what = f"{n} matching commits, newest {sha[:8]}" if n > 1 else f"commit {sha[:8]}"
        via = "" if ci_sha == sha else f" via pushed head {ci_sha[:8]}"
        commit_url = f"https://github.com/{self.repo}/commit/{sha}"
        details = {"sha": sha, "ci_sha": ci_sha, "source": source, "branch": check_branch,
                   "configured_branch": self.branch,
                   "matched": [{"sha": cm["sha"], "message": (cm.get("commit") or {}).get("message", "").split("\n")[0][:120]}
                               for cm in matched],
                   "ci": [{"id": r.get("id"), "name": r.get("name"), "status": r.get("status"),
                           "conclusion": r.get("conclusion"), "url": r.get("html_url")} for r in ci]}
        if not ci:
            return Evidence(self.name, "refuted" if window_closed else "pending",
                            f"{what} on {check_branch}, but no CI run found", commit_url, details)
        bad = [r for r in ci if r.get("status") == "completed"
               and r.get("conclusion") not in OK_CONCLUSIONS
               and r.get("conclusion") not in INCONCLUSIVE_CONCLUSIONS]
        if bad:
            return Evidence(self.name, "refuted",
                            f"{what} on {check_branch}; CI {bad[0].get('name')} "
                            f"{bad[0].get('conclusion')}{via} (run {bad[0].get('id')})",
                            bad[0].get("html_url") or commit_url, details)
        if any(r.get("status") != "completed" for r in ci):
            return Evidence(self.name, "pending", f"{what} on {check_branch}; CI still running{via}",
                            commit_url, details)
        cancelled = [r for r in ci if r.get("conclusion") in INCONCLUSIVE_CONCLUSIONS]
        if cancelled:
            # Latest attempt of at least one workflow was cancelled; not a false success.
            return Evidence(self.name, "unknown",
                            f"{what} on {check_branch}; CI {cancelled[0].get('name')} "
                            f"cancelled{via} (run {cancelled[0].get('id')}) — inconclusive",
                            cancelled[0].get("html_url") or commit_url, details)
        ids = ", ".join(str(r.get("id")) for r in ci)
        return Evidence(self.name, "verified",
                        f"{what} on {check_branch} ({source}); CI green{via} (run {ids})",
                        commit_url, details)
