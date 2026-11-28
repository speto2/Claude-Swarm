import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
AGENTS = ROOT / "agents"
SKILL_DIR = ROOT / "skills" / "swarm"
HEADER = "| id | title | owner | status | files | check | depends | fixes |"
MODELS = {"haiku", "sonnet", "opus", "fable", "inherit"}


def read(path):
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def split(path):
    """Return (frontmatter lines, body text) of an agent file."""
    text = read(AGENTS / path)
    if not text.startswith("---\n") or "\n---\n" not in text[4:]:
        raise ValueError("no frontmatter in %s" % path)
    front, body = text[4:].split("\n---\n", 1)
    return front.splitlines(), body


def frontmatter(name):
    """Return the frontmatter of agents/<name> as a dict; a line without ':' raises ValueError naming file and line."""
    fm = {}
    for i, line in enumerate(split(name)[0], 2):  # line 1 of the file is the opening ---
        if ":" not in line:
            raise ValueError("%s line %d: no ':' in %r" % (name, i, line))
        k, v = line.split(":", 1)
        fm[k.strip()] = v.strip()
    return fm


class AgentsTest(unittest.TestCase):
    def test_tools_lines(self):
        expect = {
            "swarm-worker.md": "tools: Read, Edit, Write, Bash, Grep, Glob, SendMessage",
            "swarm-worker-web.md": "tools: Read, Edit, Write, Bash, Grep, Glob, SendMessage, WebFetch, WebSearch",
        }
        for name, line in expect.items():
            front, _ = split(name)
            tools = [l for l in front if l.startswith("tools:")]
            self.assertEqual(tools, [line], name)

    def test_same_body(self):
        a, b = split("swarm-worker.md")[1], split("swarm-worker-web.md")[1]
        self.assertTrue(a.strip())
        self.assertEqual(a, b)

    def test_frontmatter_keys_and_name(self):
        for name in ("swarm-worker", "swarm-worker-web"):
            fm = frontmatter(name + ".md")
            self.assertEqual(list(fm), ["name", "description", "tools", "model"], name)
            self.assertEqual(fm["name"], name)
            self.assertTrue(fm["description"].strip(), name + " description empty")
            self.assertIn(fm["model"].strip(), MODELS, name)


class SkillTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = read(SKILL_DIR / "SKILL.md")
        if not cls.text.startswith("---\n"):
            raise ValueError("SKILL.md has no frontmatter")
        parts = cls.text.split("\n---\n", 1)
        cls.front = parts[0].splitlines()[1:]
        cls.body = parts[1]

    def test_frontmatter(self):
        self.assertIn("name: swarm", self.front)
        self.assertIn("disable-model-invocation: true", self.front)

    def test_scripts_exist(self):
        # body refers to scripts as "$B/<name>" (B=<base>/scripts) or "scripts/<name>"
        names = set(re.findall(r"(?:\$B|scripts)/([\w.-]+\.(?:py|sh))", self.body))
        self.assertTrue({"swarm-run.py", "swarm-dash.py", "open-window.sh"} <= names, names)
        for n in names:
            self.assertTrue((SKILL_DIR / "scripts" / n).is_file(), n)

    def test_agent_tiers_exist(self):
        # the planner prompt holds the tier list, the body names the tiers it spawns
        tiers = set(re.findall(r"`(swarm-worker[\w-]*)`", self.body + read(SKILL_DIR / "planner.md")))
        self.assertTrue({"swarm-worker", "swarm-worker-web"} <= tiers, tiers)
        for t in tiers:
            self.assertTrue((AGENTS / (t + ".md")).is_file(), t)

    def test_planner_brief(self):
        self.assertIn("<base>/planner.md", self.body)
        text = read(SKILL_DIR / "planner.md")
        for s in ("TASKS", "WORKERS", "HUB", "NOTES", HEADER):
            self.assertIn(s, text)
        self.assertIn(HEADER, self.body)  # section 5's init example uses the same header

    def test_planner_safeguards(self):
        text = read(SKILL_DIR / "planner.md")
        self.assertIn("`WAITING`", text)  # a subagent that ends its turn has handed back
        self.assertIn("Read-only", text)  # planner edits would land before the snapshot, unreviewed
        plan = self.body.split("## 2. Plan", 1)[1].split("## 3.", 1)[0]
        for s in ("`WAITING`", "`continue`", "header row", "its `owner`", "beyond its task's files", "overrides",
                  "git top level", "every WORKERS tier",
                  "as a message"):  # after `continue` the plan comes by SendMessage: one hand-back per agent
            self.assertIn(s, plan)
        preview = self.body.split("## 4. Preview", 1)[1].split("## 5.", 1)[0]
        self.assertIn("`--keep` yourself", preview)  # the planner can't act on run settings

    def test_usage_block_matches_readme(self):
        def usage(text):
            m = re.search(r"^Usage: /swarm.*?\n(?=```)", text, re.M | re.S)
            self.assertIsNotNone(m)
            return m.group(0)
        a, b = usage(self.text), usage(read(ROOT / "README.md"))
        self.assertIn("Examples:", a)
        self.assertEqual(a, b)


class PreflightTest(unittest.TestCase):
    def setUp(self):
        self.front, self.body = split("git-preflight.md")
        self.fm = frontmatter("git-preflight.md")

    def test_frontmatter(self):
        self.assertEqual(set(self.fm), {"name", "description", "tools", "model", "effort"})
        self.assertEqual((self.fm["name"], self.fm["model"], self.fm["effort"], self.fm["tools"]),
                         ("git-preflight", "haiku", "medium", "Bash"))

    def test_output_contract(self):
        for s in ("**Verdict:**", "**Cause:**", "**Evidence:**", "**Healed:**", "**User action:**", "READY", "BLOCKED"):
            self.assertIn(s, self.body)

    def test_safety_rules(self):
        for s in ("sudo", "ssh-add", "force-push", "git branch -D", "git reset"):
            self.assertIn(s, self.body)  # each named in the never-do rules

    def test_upstream_remote(self):
        self.assertIn("@{u}", self.body)
        self.assertIn('git config "branch.$(git branch --show-current).remote"', self.body)
        self.assertIn("ambiguous remote", self.body)
        self.assertIn("git remote get-url --push", self.body)
        self.assertIn("the text after `://` and any `user@`", self.body)
        for s in ("the part before the first", "GitHub remotes only", "git remote get-url origin"):
            self.assertNotIn(s, self.body)

    def test_ssh_and_branch_state(self):
        for s in ("timeout 20 ssh -T -o BatchMode=yes -o ConnectTimeout=10 git@github.com 2>&1",
                  "124", "ssh timed out (an agent may be waiting for a passphrase)",
                  "ssh -G github.com | grep -i '^identityagent'",
                  "Could not resolve hostname", "Host key verification failed", "Permission denied",
                  "behind upstream by N; pull before pushing", "diverged from upstream", "git pull --rebase",
                  "Never change the working tree or local branches when the working tree is dirty; `git fetch` is allowed.",
                  "except the HEAL in step 5"):
            self.assertIn(s, self.body)

    def test_remote_with_slash_is_read_from_config(self):
        # bug 2: a remote named "team/fork" must come back whole, not cut at the first "/"
        cmd = re.search(r'`(git config "branch\.\$\(git branch --show-current\)\.remote")`', self.body).group(1)
        env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
        with tempfile.TemporaryDirectory() as tmp:
            repo, bare = os.path.join(tmp, "repo"), os.path.join(tmp, "bare.git")
            def git(*a, cwd=repo):
                return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=cwd, env=env,
                                      check=True, capture_output=True, text=True)
            os.mkdir(repo)
            git("init", "-q", "--bare", bare, cwd=tmp)
            git("init", "-q", "-b", "main")
            git("commit", "-q", "--allow-empty", "-m", "x")
            git("remote", "add", "team/fork", bare)
            git("push", "-q", "-u", "team/fork", "main")
            out = subprocess.run(["bash", "-c", cmd], cwd=repo, env=env, capture_output=True, text=True)
            self.assertEqual(out.stdout.strip(), "team/fork", out.stderr)

    def test_https_and_other_hosts(self):
        self.assertIn("gh auth status", self.body)
        self.assertIn("HTTPS auth not checked", self.body)
        self.assertIn("not GitHub", self.body)

    def test_linked_worktree_no_heal(self):
        self.assertIn("--git-common-dir", self.body)
        self.assertIn("linked worktree", self.body)
        self.assertIn("upstream gone in a linked worktree", self.body)

    def test_detached_head(self):
        self.assertIn("prints nothing (detached HEAD), skip the `git config` lookup", self.body)

    def test_check4_order_and_fetch(self):
        c4 = self.body.split("\n4. ", 1)[1].split("\n5. ", 1)[0]
        net = next(l for l in c4.splitlines() if "Could not resolve hostname" in l)
        self.assertNotIn("curl", net)  # a curl failure must not mask host-key or permission errors
        self.assertIn("also when curl fails or prints nothing", c4)
        perm = c4.split('"Permission denied"', 1)[1]
        self.assertIn("configured IdentityAgent", perm)
        self.assertLess(perm.index("other than `$SSH_AUTH_SOCK`"), perm.index("The agent has no identities"))
        for s in ('GIT_TERMINAL_PROMPT=0 git fetch --prune -- "<remote>"', "GIT_TERMINAL_PROMPT=0 git pull --ff-only"):
            self.assertIn(s, self.body)


TEMPLATE = ('`cd "<root>" && d=$(mktemp -d) && { <command>; } > "$d/1.log" 2>&1; '
            'echo "exit $?; log $d/1.log"`')


class TestRunnerTest(unittest.TestCase):
    def setUp(self):
        self.front, self.body = split("test-runner.md")
        self.fm = frontmatter("test-runner.md")

    def test_frontmatter(self):
        self.assertEqual(set(self.fm), {"name", "description", "tools", "model", "effort"})
        self.assertEqual((self.fm["name"], self.fm["model"], self.fm["effort"]), ("test-runner", "haiku", "low"))
        self.assertNotIn("Edit", self.fm["tools"])
        self.assertNotIn("Write", self.fm["tools"])

    def test_report_format(self):
        for s in ("**Result:**", "PASS", "FAIL", "NO TESTS FOUND", "**Commands:**", "**Failures:**", "**Counts:**"):
            self.assertIn(s, self.body)

    def test_no_tests_and_long_output(self):
        for s in ("never install", "mktemp", "40 lines", "and N more", "File \"", "600000"):
            self.assertIn(s, self.body)

    def test_pinned_wording(self):
        for s in ("the text between `Project root: ` and `. Run`", "split it on `; ` outside quotes", "`/1.log`",
                  "`cd`, `mktemp`, `echo`, `grep`, `tail`, `head`",
                  "the Bash tool's `timeout` parameter to 600000", "`<cmd> — timed out`",
                  "`[tool.pytest`", "`pytest.ini`", "`tox.ini` with a `[pytest]` section", "`python3 -m pytest`",
                  "grep -v -E '( \\.\\.\\. ok| PASSED)$'", TEMPLATE):
            self.assertIn(s, self.body)
        self.assertNotIn("cd <root>", self.body)
        self.assertNotIn("with that period dropped", self.body)

    def test_report_source_and_log_reading(self):
        self.assertIn("**Commands:** (source: <source>)", self.body.split("### Report", 1)[1])
        self.assertIn('tail -n 20 "<log>"', self.body)
        self.assertNotIn(" <log>", self.body)  # every log path quoted
        pat = re.search(r"grep -v -E '([^']*)'", self.body).group(1)
        out = subprocess.run(["grep", "-v", "-E", pat], capture_output=True, text=True,
                             input="test_assert_x ... ok\ntests/t.py::test_Error PASSED\nFAIL: x\n")
        self.assertEqual(out.stdout, "FAIL: x\n")

    def run_template(self, command):
        # bug 1: the step-3 template must run as one Bash call, in a root with a space, and print the log path
        m = re.search(r'`(cd "<root>" && d=\$\(mktemp -d\)[^`]*)`', self.body)
        self.assertIsNotNone(m)
        with tempfile.TemporaryDirectory(prefix="a root ") as root:
            script = m.group(1).replace("<root>", root).replace("<command>", command)
            out = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
            return out.stdout.strip()

    def test_template_runs(self):
        for command, code in (("true", 0), ("false", 1)):
            out = self.run_template(command)
            m = re.fullmatch(r"exit %d; log (/.+/1\.log)" % code, out)
            try:
                self.assertIsNotNone(m, out)
                self.assertTrue(os.path.isfile(m.group(1)), out)
            finally:
                if m:
                    shutil.rmtree(os.path.dirname(m.group(1)), ignore_errors=True)


class WorkerTypesTest(unittest.TestCase):
    def rows(self):
        sec = read(SKILL_DIR / "SKILL.md").split("## Worker types", 1)[1].split("\n## ", 1)[0]
        return [[c.strip().strip("`") for c in l.strip().strip("|").split("|")] for l in sec.splitlines() if l.startswith("| `")]

    def test_table_shape(self):
        rows = self.rows()
        self.assertLessEqual({"swarm-worker", "swarm-worker-web", "general-purpose", "git-preflight", "test-runner"}, {r[0] for r in rows})
        for r in rows:
            self.assertEqual(len(r), 4, r); self.assertIn(r[1], {"worker", "helper"}, r)

    def test_pinned_rows_match_frontmatter(self):
        for name, _, model, effort in self.rows():
            path = AGENTS / (name + ".md")
            if name == "general-purpose":
                continue
            fm = frontmatter(path.name)
            if model == "run":
                self.assertEqual(effort, "run", name)
                self.assertNotIn("effort", fm, name)
            else:
                self.assertEqual((fm["model"], fm.get("effort")), (model, effort), name)

    def test_every_agent_file_in_table(self):
        names = {r[0] for r in self.rows()}
        for p in AGENTS.glob("*.md"):
            self.assertIn(p.stem, names)

    def test_helpers_spawned_unpinned_args(self):
        body = read(SKILL_DIR / "SKILL.md")
        final = body.split("## 9. Final review", 1)[1].split("## 10.", 1)[0]
        self.assertIn("`test-runner`", final)
        self.assertIn("no `model` or `effort`", final)
        types = body.split("## Worker types", 1)[1].split("\n## ", 1)[0]
        self.assertIn("spawn `git-preflight` (no `model` or `effort`) before `git push`, and stop if it returns `BLOCKED`", types)

    def test_test_runner_spawn_rules(self):
        text = read(SKILL_DIR / "SKILL.md")
        for s in ("in the background", "Commands: <cmd>; <cmd>", "bash -c '...'",
                  "the spawn fails with an unknown agent type", "run the checks again with `test-runner`",
                  "Unverified or left", "pinned types get neither",
                  "TaskStop every running worker and helper"):
            self.assertIn(s, text)


class ReadmeInstallTest(unittest.TestCase):
    def setUp(self):
        self.readme = read(ROOT / "README.md")
        by_hand = self.readme.split("### By hand", 1)[1].split("\n## ", 1)[0]
        uninstall = self.readme.split("## Uninstall", 1)[1].split("\n## ", 1)[0]
        blocks = [re.findall(r"```bash\n(.*?)```", sec, re.S) for sec in (by_hand, uninstall)]
        self.assertEqual([len(b) for b in blocks], [1, 1])
        self.install, self.uninstall = blocks[0][0], blocks[1][0]
        self.expected = ["skills/swarm"] + sorted("agents/" + p.name for p in AGENTS.glob("*.md"))
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = pathlib.Path(self.tmp.name)

    def run_block(self, script, cwd=ROOT):
        env = dict(os.environ, HOME=str(self.home), PWD=str(cwd))
        return subprocess.run(["bash", "-c", script], cwd=cwd, env=env, capture_output=True, text=True)

    def links(self):
        return {str(p.relative_to(self.home)): os.readlink(p)
                for p in self.home.rglob("*") if p.is_symlink()}

    def test_install_links_rerun_and_uninstall(self):
        self.assertEqual(self.run_block(self.install).returncode, 0)
        want = {".claude/" + p: str(ROOT / p) for p in self.expected}
        self.assertEqual(self.links(), want)
        again = self.run_block(self.install)
        self.assertEqual((again.returncode, self.links()), (0, want))
        for _ in range(2):  # a second uninstall finds nothing to remove and still exits 0
            self.assertEqual(self.run_block(self.uninstall).returncode, 0)
            self.assertEqual(self.links(), {})

    def test_real_file_is_kept(self):
        mine = self.home / ".claude" / "agents" / "git-preflight.md"
        mine.parent.mkdir(parents=True)
        mine.write_text("mine")
        self.assertEqual(self.run_block(self.install).returncode, 0)
        self.assertFalse(mine.is_symlink())
        self.assertEqual(mine.read_text(), "mine")
        self.assertEqual(self.run_block(self.uninstall).returncode, 0)
        self.assertEqual((mine.is_symlink(), mine.read_text()), (False, "mine"))
        self.assertEqual(self.links(), {})

    def test_install_from_wrong_folder_links_nothing(self):
        with tempfile.TemporaryDirectory() as empty:
            out = self.run_block(self.install, cwd=empty)
        self.assertEqual(self.links(), {})
        self.assertIn("repository root", out.stdout)

    def test_install_covers_all_agents(self):
        self.assertIn("agents/*.md", self.readme)
        self.assertIn("every file in ~/Claude-Swarm/agents", self.readme)

    def test_uninstall_only_own_links(self):
        sec = self.readme.split("## Uninstall", 1)[1].split("\n## ", 1)[0]
        self.assertIn("readlink", sec)
        self.assertIn("agents/*.md", sec)

    def test_worker_types_lists_helpers(self):
        sec = self.readme.split("## Worker types", 1)[1].split("\n## ", 1)[0]
        for s in ("`git-preflight`", "`test-runner`", "haiku"):
            self.assertIn(s, sec)


if __name__ == "__main__":
    unittest.main()
