"""Exercise the actual shell entry points with a bare Git remote; never call GitHub."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/rolling_pr.sh"
GH = """#!/bin/sh
case "$1:$2" in
 api:--paginate) cat "$PULLS";;
 api:*) printf '%s\\n' "$LIVE_MAIN";;
 auth:setup-git) :;;
 pr:create) echo https://github.com/example/project/pull/42;;
 pr:view) cat "$STATE";;
 pr:merge) printf '%s\\n' "$*" >> "$CALLS";;
 *) exit 17;;
esac
"""


class Delivery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.run_cmd("git", "init", "-q", "--bare", "origin")
        self.run_cmd("git", "init", "-q", "-b", "main", "w")
        self.work = self.root / "w"
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        self.git("remote", "add", "origin", str(self.root / "origin"))
        for p in ("scripts", "build"):
            (self.work / p).mkdir()
        (self.work / "scripts/verify_release.py").write_text("import os, sys\nassert 'GH_TOKEN' not in os.environ\nassert sys.argv[1:] == ['--check', '--remote']\n")
        (self.work / "build/release_spec.json").write_text('{"stable_release_version":"v1.0.1"}')
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        self.base = self.git("rev-parse", "HEAD")
        self.git("push", "-q", "origin", "main")
        self.git("commit", "--allow-empty", "-qm", "assets")
        self.git("commit", "--allow-empty", "-qm", "profile pins assets")
        self.head = self.git("rev-parse", "HEAD")
        for cmd, body in {"gh": GH, "sleep": "#!/bin/sh\nexit 86\n"}.items():
            (self.root / cmd).write_text(body)
            (self.root / cmd).chmod(0o755)
        self.branch = "automation/stable-rolling-11-1"
        self.env = dict(os.environ, PATH=str(self.root) + ":" + os.environ["PATH"],
                        GH_TOKEN="dummy", GITHUB_REPOSITORY="example/project", EXPECTED_SHA=self.base,
                        LIVE_MAIN=self.base, GITHUB_RUN_ID="11", GITHUB_RUN_ATTEMPT="1",
                        GITHUB_STEP_SUMMARY=str(self.root / "summary"), GITHUB_OUTPUT=str(self.root / "output"), PULLS=str(self.root / "pulls"),
                        STATE=str(self.root / "state"), CALLS=str(self.root / "calls"),
                        BRANCH=self.branch, PR="42", HEAD_SHA=self.head)
        (self.root / "pulls").write_text("[]")
        self.state = dict(state="OPEN", baseRefName="main", headRefName=self.branch, headRefOid=self.head,
                          isCrossRepository=False, mergeStateStatus="CLEAN", reviewDecision="",
                          statusCheckRollup=[dict(workflowName="LoonKit Production CI", name="production",
                                                  status="COMPLETED", conclusion="SUCCESS")])

    def run_cmd(self, *cmd, cwd=None):
        return subprocess.run(cmd, cwd=cwd or self.root, check=True,
                              text=True, capture_output=True).stdout.strip()

    def git(self, *args):
        return self.run_cmd("git", *args, cwd=self.work)

    def invoke(self, action):
        (self.root / "state").write_text(json.dumps(self.state))
        return subprocess.run(["bash", str(SCRIPT), action], cwd=self.work, env=self.env,
                              capture_output=True, text=True, timeout=5)

    def test_protected_delivery(self):
        for action in ("stage", "propose", "merge"):
            p = self.invoke(action)
            self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        self.assertEqual((self.root / "output").read_text().splitlines(),
                         ["branch=" + self.branch, "head=" + self.head, "pr=42"])
        self.assertEqual(self.git("ls-remote", "origin", "refs/heads/main").split()[0], self.base)
        self.assertEqual(self.git("ls-remote", "origin", "refs/heads/" + self.branch).split()[0], self.head)
        self.assertEqual((self.root / "calls").read_text().strip(),
                         "pr merge 42 --repo example/project --merge --match-head-commit " + self.head)

    def test_open_candidate_or_no_change_is_not_republished(self):
        (self.root / "pulls").write_text(json.dumps([{"head": {"repo": {"full_name": "example/project"},
                                                  "ref": self.branch}, "html_url": "existing"}]))
        self.assertIn("No duplicate", self.invoke("stage").stdout)
        self.git("checkout", "-q", "--detach", self.base)
        self.assertIn("No rolling changes", self.invoke("stage").stdout)
        self.assertFalse((self.root / "output").exists())

    def test_unconfigured_schedule_is_harmless_and_noop_stays_green(self):
        self.env.update(REQUIRE_APP="true", APP_CLIENT_ID="")
        result = self.invoke("stage")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("No branch, PR, or release", result.stdout)
        self.assertFalse(self.git("ls-remote", "origin", "refs/heads/" + self.branch))
        self.git("checkout", "-q", "--detach", self.base)
        self.assertEqual(self.invoke("stage").returncode, 0)

    def test_no_token_no_merge(self):
        self.env["GH_TOKEN"] = ""
        self.assertIn("No dedicated", self.invoke("merge").stdout)
        self.assertFalse((self.root / "calls").exists())

    def test_refuses_stale_main(self):
        self.env["LIVE_MAIN"] = self.head
        for action in ("stage", "propose", "merge"):
            with self.subTest(action=action):
                self.assertNotEqual(self.invoke(action).returncode, 0)
        self.assertFalse((self.root / "calls").exists())

    def test_refuses_rewritten_heads_and_nonpassing_checks(self):
        good = self.state.copy()
        original = good["statusCheckRollup"][0]
        states = [dict(headRefOid=self.base), dict(baseRefName="other"), dict(isCrossRepository=True),
                  dict(mergeStateStatus="DIRTY"), dict(reviewDecision="REVIEW_REQUIRED"),
                  dict(statusCheckRollup=[]), dict(reviewDecision="CHANGES_REQUESTED"),
                  dict(statusCheckRollup=[dict(original, workflowName="unrelated")]),
                  dict(statusCheckRollup=[dict(original, conclusion="FAILURE")])]
        for change in states:
            with self.subTest(change=change):
                self.state = dict(good, **change)
                self.assertNotEqual(self.invoke("merge").returncode, 0)
                self.assertFalse((self.root / "calls").exists())


if __name__ == "__main__":
    unittest.main()
