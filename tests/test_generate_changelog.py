# SPDX-FileCopyrightText: 2026 Gary Frattarola <garyf@parkviewlab.ai>
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for scripts/generate-changelog.

Run from the repository root:

    python3 -m unittest discover -s tests -v

Standard library only, and offline. The script has no .py suffix, so it is loaded
by path. Every history is built in a temporary repository, GitHub's commits made
under GitHub's committer identity; the pull requests are supplied as recorded JSON
in the shape GitHub's REST API returns, never read from GitHub; and the model call
is made against a stub anthropic module placed in sys.modules. The tests skip when
git is not installed.

The measurement's histories (tests/acceptance/evidence/build_synthetic.py) are
rebuilt here and checked against what was stated for them, with the correction of
ruling 9b (D8, 2026-09-18; tests/acceptance/README.md, Decided); the acceptance
run, which needs the network, is tests/acceptance/.
"""

from __future__ import annotations

import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "generate-changelog"
GIT = shutil.which("git")


def load_script():
    loader = importlib.machinery.SourceFileLoader("generate_changelog", str(SCRIPT))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = module
    loader.exec_module(module)
    return module


gc = load_script()

SLUG = "ParkviewLab/example"
DEV = ("Dev Person", "dev@example.org")
GH = ("GitHub", "noreply@github.com")
BOT = ("github-actions[bot]", "41898282+github-actions[bot]@users.noreply.github.com")

PYPROJECT = '[project]\nname = "synth-app"\nversion = "{version}"\ndescription = "A synthetic app"\nrequires-python = ">=3.11"\ndependencies = ["requests{spec}"]\n'
UVLOCK = """version = 1
requires-python = ">=3.11"

[[package]]
name = "requests"
version = "2.32.3"
source = {{ registry = "https://pypi.org/simple" }}

[[package]]
name = "synth-app"
version = "{version}"
source = {{ editable = "." }}
dependencies = [
    {{ name = "requests" }},
]

[package.metadata]
requires-dist = [{{ name = "requests", specifier = "{spec}" }}]
"""
PACKAGE_JSON = '{{\n  "name": "synth-web",\n  "version": "{version}",\n  "description": "A synthetic web app",\n  "dependencies": {{"left-pad": "^1.3.0"}}\n}}\n'
PACKAGE_LOCK = """{{
  "name": "synth-web",
  "version": "{version}",
  "lockfileVersion": 3,
  "requires": true,
  "packages": {{
    "": {{
      "name": "synth-web",
      "version": "{version}",
      "dependencies": {{"left-pad": "^1.3.0"}}
    }},
    "node_modules/left-pad": {{
      "version": "1.3.0"
    }}
  }}
}}
"""
CARGO_TOML = '[package]\nname = "synth-rs"\nversion = "{version}"\nedition = "2021"\n\n[dependencies]\nserde = "1"\n'
CARGO_LOCK = """version = 4

[[package]]
name = "serde"
version = "1.0.210"

[[package]]
name = "synth-rs"
version = "{version}"
dependencies = [
 "serde",
]
"""


class Repo:
    """A temporary repository whose commits carry fixed dates and chosen identities."""

    def __init__(self, path: Path) -> None:
        path.mkdir(parents=True)
        self.path = path
        self.t = 1_780_000_000
        self.git("init", "-q", "-b", "main")

    def git(self, *args: str, author=DEV, committer=DEV) -> str:
        self.t += 60
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(
            GIT_AUTHOR_NAME=author[0],
            GIT_AUTHOR_EMAIL=author[1],
            GIT_COMMITTER_NAME=committer[0],
            GIT_COMMITTER_EMAIL=committer[1],
            GIT_AUTHOR_DATE=f"{self.t} +0000",
            GIT_COMMITTER_DATE=f"{self.t} +0000",
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_NOSYSTEM="1",
        )
        result = subprocess.run(
            [GIT, "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", "-c", "advice.detachedHead=false", *args],
            cwd=self.path,
            env=env,
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            raise AssertionError(f"git {' '.join(args)} failed: {result.stderr}")
        return result.stdout.strip()

    def write(self, rel: str, text: str) -> None:
        f = self.path / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8")

    def append(self, rel: str, text: str) -> None:
        f = self.path / rel
        self.write(rel, (f.read_text(encoding="utf-8") if f.exists() else "") + text)

    def commit(self, message: str, author=DEV, committer=DEV, empty: bool = False) -> str:
        self.git("add", "-A")
        self.git("commit", "-q", *(["--allow-empty"] if empty else []), "-m", message, author=author, committer=committer)
        return self.head()

    def head(self) -> str:
        return self.git("rev-parse", "HEAD")

    def checkout(self, branch: str, new: bool = False) -> None:
        self.git("checkout", "-q", *(["-b"] if new else []), branch)

    def merge(self, branch: str, *messages: str, committer=DEV) -> str:
        args = [a for m in messages for a in ("-m", m)]
        self.git("merge", "-q", "--no-ff", branch, *args, committer=committer)
        return self.head()

    def pick(self, sha: str, *options: str) -> str:
        self.git("cherry-pick", *options, sha)
        return self.head()

    def tag(self, name: str) -> None:
        self.git("tag", "-a", name, "-m", name)

    def short(self, sha: str) -> str:
        return sha[:7]


def rest_pr(n: int, title: str, merge_commit: str | None, *, body: str = "", base: str = "develop",
            head: str | None = None, fork: bool = False, merged: bool = True) -> dict:
    """One pull request as GET /repos/{owner}/{repo}/pulls returns it."""
    return {
        "number": n,
        "title": title,
        "body": body,
        "merged_at": "2026-09-17T00:00:00Z" if merged else None,
        "merge_commit_sha": merge_commit,
        "base": {"ref": base, "repo": {"full_name": SLUG}},
        "head": {"ref": head or f"branch-{n}", "repo": {"full_name": "someone/example" if fork else SLUG}},
    }


class StubAnthropic:
    """A stand-in for the anthropic module, recording every call it receives."""

    def __init__(self, response=None, error: Exception | None = None) -> None:
        self.response, self.error, self.calls = response, error, []

    def module(self) -> types.ModuleType:
        stub = self
        mod = types.ModuleType("anthropic")

        class Anthropic:
            def __init__(self, **kwargs) -> None:
                self.beta = types.SimpleNamespace(messages=types.SimpleNamespace(create=stub.create))

        mod.Anthropic = Anthropic
        return mod

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.response


def answer(text: str | None, stop: str = "end_turn", category: str | None = None, model: str = "claude-opus-5"):
    content = [types.SimpleNamespace(type="text", text=text)] if text is not None else []
    details = types.SimpleNamespace(category=category) if stop == "refusal" else None
    return types.SimpleNamespace(stop_reason=stop, content=content, model=model, stop_details=details)


@unittest.skipUnless(GIT, "git is not installed")
class Fixture(unittest.TestCase):
    """A temporary repository, the pull requests GitHub would return for it, and a clean environment."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="gc-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GITHUB_", "ANTHROPIC_", "GIT_"))}
        env.update(GITHUB_REPOSITORY=SLUG, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.repo = Repo(self.tmp / "repo")
        self.prs: list[dict] = []

    # -- building histories
    def squash(self, n: int, title: str, files: dict[str, str], *, message_body: str | None = None, **pr) -> str:
        for rel, text in files.items():
            self.repo.write(rel, text)
        sha = self.repo.commit(f"{title} (#{n})\n\n{message_body or '* ' + title}", DEV, GH)
        self.prs.append(rest_pr(n, pr.pop("api_title", title), sha, **pr))
        return sha

    def branch_commits(self, branch: str, commits: list[tuple[str, dict[str, str]]]) -> list[str]:
        self.repo.checkout(branch, new=True)
        shas = []
        for message, files in commits:
            for rel, text in files.items():
                self.repo.write(rel, text)
            shas.append(self.repo.commit(message))
        return shas

    def real_merge(self, n: int, title: str, branch: str, into: str, *, titled: bool = True, **pr) -> str:
        self.repo.checkout(into)
        if titled:
            sha = self.repo.merge(branch, f"{title} (#{n})", pr.get("body") or "Merged.", committer=GH)
        else:
            sha = self.repo.merge(branch, f"Merge pull request #{n} from example/{branch}", title, committer=GH)
        self.prs.append(rest_pr(n, pr.pop("api_title", title), sha, head=pr.pop("head", branch), **pr))
        return sha

    # -- running the script
    def pull_requests(self) -> dict:
        prs = (gc.pull_request_from_rest(obj) for obj in self.prs)
        return {pr.number: pr for pr in prs if pr is not None}

    def build(self, tag: str):
        return gc.build_list(gc.Git(self.repo.path), self.pull_requests(), tag)

    def run_main(self, *argv: str, prs: list[dict] | None = None) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(gc, "fetch_pull_requests", return_value=list(self.prs if prs is None else prs)) as fetch,
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = gc.main(list(argv))
        self.fetch = fetch
        return code, out.getvalue(), err.getvalue()

    def body(self) -> str:
        return (self.repo.path / "release-body.md").read_text(encoding="utf-8")

    # -- reading a result
    @staticmethod
    def groups(result) -> dict[str, list[int]]:
        return {g: [e.number for e in v] for g, v in result.groups.items()}

    @staticmethod
    def direct(result) -> list[str]:
        return [d.subject for d in result.direct]

    @staticmethod
    def kept_out(result) -> tuple[list[int], list[int]]:
        return [c.number for c in result.carriers], [s.number for s in result.shipped]

    def bookkeeping(self, result) -> dict[str, str]:
        return {b.subject: b.reason for b in result.bookkeeping}


# --------------------------------------------------------------------------- #
# R1: the range
# --------------------------------------------------------------------------- #


class RangeTests(Fixture):
    def test_first_release_is_the_whole_history_and_lists_the_root_commit(self) -> None:
        r = self.repo
        r.write("README.md", "# example\n")
        root = r.commit("chore: initial commit")
        r.checkout("develop", new=True)
        self.squash(1, "feat: greet by name", {"app.py": "print('hello')\n"})
        r.checkout("main")
        r.merge("develop", "Release: develop → main for v0.1.0")
        r.tag("v0.1.0")
        result = self.build("v0.1.0")
        self.assertIsNone(result.prev)
        self.assertEqual(result.commit_count, 3)
        self.assertEqual(self.groups(result), {"Features": [1]})
        self.assertEqual(
            result.render(),
            f"### Features\n\n- Greet by name (#1)\n\n### Direct commits\n\n- chore: initial commit ({root[:7]})",
        )

    def test_previous_tag_is_the_highest_below_by_its_three_numbers(self) -> None:
        r = self.repo
        for version in ("0.2.0", "0.9.0"):
            r.append("log.txt", f"{version}\n")
            r.commit(f"work before v{version}")
            r.tag(f"v{version}")
        r.append("log.txt", "next\n")
        r.commit("work before v0.10.0")
        r.git("tag", "v0.10.0-rc1")  # not vX.Y.Z: never a previous tag
        r.git("tag", "latest")
        r.append("log.txt", "more\n")
        r.commit("more work before v0.10.0")
        r.tag("v0.10.0")
        git = gc.Git(r.path)
        self.assertEqual(gc.previous_tag(git, "v0.10.0"), "v0.9.0")
        self.assertEqual(gc.previous_tag(git, "v0.9.0"), "v0.2.0")
        self.assertIsNone(gc.previous_tag(git, "v0.2.0"))
        result = self.build("v0.10.0")
        self.assertEqual(result.prev, "v0.9.0")
        self.assertEqual(self.direct(result), ["work before v0.10.0", "more work before v0.10.0"])


# --------------------------------------------------------------------------- #
# R2: the commits of a pull request
# --------------------------------------------------------------------------- #


class AttributionTests(Fixture):
    def setUp(self) -> None:
        super().setUp()
        self.repo.write("README.md", "# example\n")
        self.root = self.repo.commit("chore: initial commit")
        self.repo.checkout("develop", new=True)

    def test_squash_commit_is_its_pull_request_and_the_last_suffix_counts(self) -> None:
        self.squash(2, "feat: greet by name", {"a.py": "A = 1\n"})
        self.repo.write("b.py", "B = 1\n")
        sha = self.repo.commit("fix: after #2 (#2) (#3)\n\n* body", DEV, GH)
        self.prs.append(rest_pr(3, "fix: after #2 (#2)", sha))
        self.repo.tag("v0.1.0")
        result = self.build("v0.1.0")
        self.assertEqual(self.groups(result), {"Features": [2], "Bug fixes": [3]})
        self.assertEqual(result.groups["Bug fixes"][0].line, "after #2 (#2)")
        self.assertEqual(result.groups["Features"][0].routes, ["squash"])

    def test_suffix_on_a_commit_github_did_not_make_is_not_believed(self) -> None:
        self.repo.write("g.py", "G = 1\n")
        sha = self.repo.commit("fix: tidy g (#99)")
        self.repo.tag("v0.1.0")
        result = self.build("v0.1.0")
        self.assertEqual(self.groups(result), {})
        self.assertEqual(self.direct(result), ["chore: initial commit", "fix: tidy g (#99)"])
        self.assertIn(f"- fix: tidy g (#99) ({sha[:7]})", result.render())
        self.assertTrue(any("(#99)" in w and "neither made by GitHub" in w for w in result.warnings))

    def test_titled_real_merge_absorbs_its_commits_and_a_merge_of_develop(self) -> None:
        r = self.repo
        self.branch_commits("feature/report", [("report: skeleton", {"report.py": "def report(): ...\n"})])
        r.checkout("develop")
        self.squash(4, "docs: usage guide", {"docs/usage.md": "# Usage\n"})  # lands while #3 is open
        r.checkout("feature/report")
        r.merge("develop", "Merge branch 'develop' into feature/report")
        r.write("report.py", "def report():\n    return 'json'\n")
        r.commit("report: JSON output")
        self.real_merge(3, "feat: report command", "feature/report", "develop", body="Adds the report command.")
        r.tag("v0.1.0")
        result = self.build("v0.1.0")
        self.assertEqual(self.groups(result), {"Features": [3], "Docs": [4]})
        self.assertEqual(self.direct(result), ["chore: initial commit"])
        entry = result.groups["Features"][0]
        self.assertEqual(entry.routes, ["merge-titled"])
        self.assertEqual(len(entry.own), 3)  # two branch commits and the merge of develop, absorbed
        self.assertEqual(result.bookkeeping, [])

    def test_merge_at_githubs_default_title_takes_the_title_github_records(self) -> None:
        self.branch_commits("fix-typo", [("correct the greeting typo", {"app.py": "print('Hello')\n"})])
        self.real_merge(5, "fix: correct the greeting typo", "fix-typo", "develop", titled=False,
                        api_title="fix: correct the greeting's typo")
        self.repo.tag("v0.1.0")
        result = self.build("v0.1.0")
        self.assertEqual(self.groups(result), {"Bug fixes": [5]})
        self.assertEqual(result.groups["Bug fixes"][0].routes, ["merge-default-title"])
        self.assertIn("- Correct the greeting's typo (#5)", result.render())
        self.assertEqual(self.direct(result), ["chore: initial commit"])

    def test_a_merge_github_gives_no_title_for_takes_its_body_and_warns(self) -> None:
        self.branch_commits("fix-typo", [("correct the greeting typo", {"app.py": "print('Hello')\n"})])
        self.real_merge(5, "fix: correct the greeting typo", "fix-typo", "develop", titled=False)
        self.prs.clear()  # GitHub lists nothing
        self.repo.tag("v0.1.0")
        result = self.build("v0.1.0")
        self.assertIn("- Correct the greeting typo (#5)", result.render())
        self.assertTrue(any("GitHub gives no title" in w for w in result.warnings))
        self.assertTrue(any("does not list as merged" in w for w in result.warnings))

    def test_a_commit_other_than_githubs_recorded_merge_commit_is_reported(self) -> None:
        self.squash(6, "feat: six", {"six.py": "6\n"})
        self.prs[-1]["merge_commit_sha"] = "0" * 40
        self.repo.tag("v0.1.0")
        result = self.build("v0.1.0")
        self.assertEqual(self.groups(result), {"Features": [6]})
        self.assertTrue(any("claims #6, but GitHub records 0000000000" in w for w in result.warnings))

    def test_a_pull_request_merged_into_a_feature_branch_stays_its_own(self) -> None:
        # D5: a GitHub-made commit among a real merge's own commits stays its own pull request's.
        self.branch_commits("feature/report", [("report: skeleton", {"report.py": "1\n"})])
        self.squash(5, "fix: report handles empty input", {"empty.py": "5\n"}, base="feature/report")
        self.real_merge(3, "feat: report command", "feature/report", "develop")
        self.repo.tag("v0.1.0")
        result = self.build("v0.1.0")
        self.assertEqual(self.groups(result), {"Features": [3], "Bug fixes": [5]})
        self.assertEqual(len(result.groups["Features"][0].own), 1)
        self.assertEqual(self.direct(result), ["chore: initial commit"])


# --------------------------------------------------------------------------- #
# R2 (c) and R4: cherry-picks and pull requests already shipped
# --------------------------------------------------------------------------- #


class PickTests(Fixture):
    def setUp(self) -> None:
        super().setUp()
        r = self.repo
        r.write("README.md", "# example\n")
        r.commit("chore: initial commit")
        r.checkout("develop", new=True)
        self.squash(1, "feat: first", {"one.py": "1\n"})
        r.checkout("main")
        r.merge("develop", "Release: develop → main for v0.1.0")
        r.tag("v0.1.0")
        r.checkout("develop")

    def promote(self, tag: str) -> None:
        self.repo.checkout("main")
        self.repo.merge("develop", f"Release: develop → main for {tag}")
        self.repo.tag(tag)

    def test_a_pick_without_trailer_is_listed_in_the_hotfix_and_not_again(self) -> None:
        # conception-space #11 and #12: squashed into develop, copied onto the release line
        # minutes later without a trailer, promoted in the next release.
        r = self.repo
        s11 = self.squash(11, "fix: ensure the prebuilt is present", {"ci.sh": "prebuilt\n"})
        s12 = self.squash(12, "fix: pin yauzl", {"deps.txt": "yauzl==1\n"})
        r.checkout("main")
        r.pick(s11)
        r.pick(s12)
        r.tag("v0.1.1")
        hotfix = self.build("v0.1.1")
        self.assertEqual(self.groups(hotfix), {"Bug fixes": [11, 12]})
        self.assertEqual([e.routes for e in hotfix.groups["Bug fixes"]], [["cherry-pick (patch-id)"]] * 2)
        self.assertEqual([e.originals for e in hotfix.groups["Bug fixes"]], [[s11], [s12]])
        r.checkout("develop")
        self.squash(14, "feat: sign the build", {"sign.sh": "sign\n"})
        self.promote("v0.2.0")
        later = self.build("v0.2.0")
        self.assertEqual(self.groups(later), {"Features": [14]})
        self.assertEqual(self.kept_out(later), ([], [11, 12]))
        self.assertEqual(self.direct(later), [])

    def test_a_pick_with_its_trailer_is_recognised_by_the_trailer(self) -> None:
        s7 = self.squash(7, "fix: seven", {"seven.py": "7\n"})
        self.repo.checkout("main")
        self.repo.pick(s7, "-x")
        self.repo.tag("v0.1.1")
        result = self.build("v0.1.1")
        self.assertEqual(self.groups(result), {"Bug fixes": [7]})
        self.assertEqual(result.groups["Bug fixes"][0].routes, ["cherry-pick (trailer)"])

    def test_a_real_merge_picked_with_m1_is_listed_under_its_number(self) -> None:
        self.branch_commits("parser", [("parser: first edge case", {"a.py": "A = 2\n"}),
                                       ("parser: second edge case", {"c.py": "C = 1\n"})])
        merge = self.real_merge(2, "fix: parser edge cases", "parser", "develop")
        self.repo.checkout("main")
        self.repo.pick(merge, "-m", "1")
        self.repo.tag("v0.1.1")
        hotfix = self.build("v0.1.1")
        self.assertEqual(self.groups(hotfix), {"Bug fixes": [2]})
        self.assertEqual(self.direct(hotfix), [])
        self.promote("v0.2.0")
        later = self.build("v0.2.0")
        self.assertEqual(self.groups(later), {})
        self.assertEqual(self.kept_out(later), ([], [2]))
        self.assertEqual(self.direct(later), [])

    def test_a_real_merge_picked_commit_by_commit_is_not_listed_again(self) -> None:
        # D8, ruling 9b: the picks are direct commits of the hotfix; the pull request
        # counts as shipped once each of its own commits has a patch-id there.
        e1, e2 = self.branch_commits("exporter", [("exporter: module", {"d.py": "D = 1\n"}),
                                                  ("exporter: wiring", {"e.py": "E = 1\n"})])
        self.real_merge(3, "feat: exporter", "exporter", "develop")
        self.repo.checkout("main")
        self.repo.pick(e1)
        self.repo.pick(e2)
        self.repo.tag("v0.1.1")
        hotfix = self.build("v0.1.1")
        self.assertEqual(self.groups(hotfix), {})
        self.assertEqual(self.direct(hotfix), ["exporter: module", "exporter: wiring"])
        self.promote("v0.2.0")
        later = self.build("v0.2.0")
        self.assertEqual(self.groups(later), {})
        self.assertEqual(self.kept_out(later), ([], [3]))
        self.assertIn("each of its 2 own commits has a patch-id", later.shipped[0].why)
        self.assertEqual(later.render(), "_No changes._")

    def test_a_real_merge_that_reapplies_a_reverted_change_is_listed(self) -> None:
        # D8 counts copies, not ancestors: #7's own commit has the patch-id of #5's squash,
        # which is its ancestor, so #7 re-applies what #6 removed and has not shipped.
        r = self.repo
        self.squash(5, "feat: widget", {"w.py": "W = 1\n"})
        self.promote("v0.2.0")
        r.checkout("develop")
        r.git("rm", "-q", "w.py")
        s6 = r.commit('Revert "feat: widget" (#6)\n\n* Revert "feat: widget"', DEV, GH)
        self.prs.append(rest_pr(6, 'Revert "feat: widget"', s6))
        self.branch_commits("reapply", [('Revert "Revert "feat: widget""', {"w.py": "W = 1\n"})])
        self.real_merge(7, 'Revert "Revert "feat: widget""', "reapply", "develop")
        self.promote("v0.3.0")
        result = self.build("v0.3.0")
        self.assertEqual(self.groups(result), {"Other changes": [6, 7]})
        self.assertEqual(self.kept_out(result), ([], []))

    def test_a_revert_reverted_in_a_later_release_is_listed_there(self) -> None:
        # Under real merges a reverted pull request comes back by reverting the revert:
        # #5 ships in v0.2.0, its revert #6 in v0.3.0, and #7, the revert of #6, in v0.4.0.
        r = self.repo
        self.branch_commits("widget", [("add widget", {"w.py": "W = 1\n"})])
        m5 = self.real_merge(5, "feat: widget", "widget", "develop")
        self.promote("v0.2.0")
        r.checkout("develop")
        r.checkout("revert-5", new=True)
        r.git("revert", "--no-edit", "-m", "1", m5)
        self.real_merge(6, 'Revert "feat: widget"', "revert-5", "develop")
        self.promote("v0.3.0")
        r.checkout("develop")
        r.checkout("reapply-5", new=True)
        r.git("revert", "--no-edit", r.git("rev-parse", "revert-5"))
        self.real_merge(7, 'Revert "Revert "feat: widget""', "reapply-5", "develop")
        self.promote("v0.4.0")
        self.assertEqual(self.groups(self.build("v0.3.0")), {"Other changes": [6]})
        later = self.build("v0.4.0")
        self.assertEqual(self.groups(later), {"Other changes": [7]})
        self.assertEqual(self.kept_out(later), ([], []))

    def test_a_hand_made_redo_of_a_reverted_real_merge_is_listed(self) -> None:
        # #7 re-picks both of #5's commits after #6 reverted #5's merge: each of #7's own
        # commits has the patch-id of one of #5's, which are its ancestors, not copies of it.
        r = self.repo
        c5a, c5b = self.branch_commits("widget", [("add widget", {"w.py": "W = 1\n"}),
                                                  ("add gadget", {"g.py": "G = 1\n"})])
        m5 = self.real_merge(5, "feat: widget and gadget", "widget", "develop")
        self.promote("v0.2.0")
        r.checkout("develop")
        r.checkout("revert-5", new=True)
        r.git("revert", "--no-edit", "-m", "1", m5)
        self.real_merge(6, "revert: widget and gadget", "revert-5", "develop")
        r.checkout("redo-5", new=True)
        r.pick(c5a)
        r.pick(c5b)
        self.real_merge(7, "feat: widget and gadget again", "redo-5", "develop")
        self.promote("v0.3.0")
        result = self.build("v0.3.0")
        self.assertEqual(self.groups(result), {"Features": [7], "Reverts": [6]})
        self.assertEqual(self.kept_out(result), ([], []))

    def test_a_real_merge_picked_commit_by_commit_through_a_hotfix_pull_request(self) -> None:
        # D8 as ruled in 9b also covers picks that reach main on a branch merged for real:
        # #9 lists the hotfix, and #3 is not listed again when its merge ships.
        e1, e2 = self.branch_commits("exporter", [("exporter: module", {"d.py": "D = 1\n"}),
                                                  ("exporter: wiring", {"e.py": "E = 1\n"})])
        self.real_merge(3, "feat: exporter", "exporter", "develop")
        self.repo.checkout("main")
        self.repo.checkout("hotfix-exporter", new=True)
        self.repo.pick(e1)
        self.repo.pick(e2)
        self.real_merge(9, "fix: ship the exporter early", "hotfix-exporter", "main", base="main")
        self.repo.tag("v0.1.1")
        self.assertEqual(self.groups(self.build("v0.1.1")), {"Bug fixes": [9]})
        self.promote("v0.2.0")
        later = self.build("v0.2.0")
        self.assertEqual(self.groups(later), {})
        self.assertEqual(self.kept_out(later), ([], [3]))

    def test_a_squash_that_reapplies_a_reverted_squash_is_listed(self) -> None:
        # Squash merging: GitHub's Revert button on #5 gives #6, and on #6 gives #7; each is
        # its own pull request's squash commit, so #7 is listed in the release that ships it.
        r = self.repo
        self.squash(5, "feat: widget", {"w.py": "W = 1\n"})
        self.promote("v0.2.0")
        r.checkout("develop")
        r.git("rm", "-q", "w.py")
        s6 = r.commit('Revert "feat: widget" (#6)\n\n* Revert "feat: widget"', DEV, GH)
        self.prs.append(rest_pr(6, 'Revert "feat: widget"', s6))
        self.squash(7, 'Revert "Revert "feat: widget""', {"w.py": "W = 1\n"})
        self.promote("v0.3.0")
        result = self.build("v0.3.0")
        self.assertEqual(self.groups(result), {"Other changes": [6, 7]})
        self.assertEqual(self.kept_out(result), ([], []))

    def test_a_direct_commit_that_a_later_pull_request_redoes_is_not_its_pick(self) -> None:
        # D6: a copy cannot precede what it copies. A commit pushed straight to develop,
        # released, reverted, and redone by a pull request is not a pick of that pull request.
        r = self.repo
        r.write("w.py", "widget\n")
        x = r.commit("feat: add the widget")
        self.promote("v0.2.0")
        r.checkout("develop")
        r.git("revert", "--no-edit", x)
        self.squash(7, "feat: add the widget", {"w.py": "widget\n"})
        self.promote("v0.3.0")
        early = self.build("v0.2.0")
        self.assertEqual(self.groups(early), {})
        self.assertEqual(self.direct(early), ["feat: add the widget"])
        later = self.build("v0.3.0")
        self.assertEqual(self.groups(later), {"Features": [7]})
        self.assertEqual(self.kept_out(later), ([], []))
        self.assertEqual(self.direct(later), ['Revert "feat: add the widget"'])

    def test_a_real_merge_that_redoes_an_earlier_direct_commit_is_listed(self) -> None:
        # D6 and D8: the direct commit is not a pick of #7's merge, and it is not a copy of
        # #7's own commit, which descends from it.
        r = self.repo
        r.write("w.py", "widget\n")
        x = r.commit("feat: add the widget")
        self.promote("v0.2.0")
        r.checkout("develop")
        r.git("revert", "--no-edit", x)
        self.branch_commits("widget", [("widget: add it", {"w.py": "widget\n"})])
        self.real_merge(7, "feat: add the widget", "widget", "develop")
        self.promote("v0.3.0")
        later = self.build("v0.3.0")
        self.assertEqual(self.groups(later), {"Features": [7]})
        self.assertEqual(self.kept_out(later), ([], []))

    def test_a_real_merge_that_reapplies_one_reverted_commit_is_listed(self) -> None:
        # D6: #7's merge has the patch-id of #5's first commit, which the merge's first parent
        # already holds, so that commit is not taken for a pick of #7 and does not ship #7.
        r = self.repo
        c5a, _ = self.branch_commits("widget", [("add widget", {"w.py": "W = 1\n"}),
                                                ("add gadget", {"g.py": "G = 1\n"})])
        self.real_merge(5, "feat: widget and gadget", "widget", "develop")
        self.promote("v0.2.0")
        r.checkout("develop")
        r.checkout("revert-widget", new=True)
        r.git("revert", "--no-edit", c5a)
        self.real_merge(6, "revert: widget", "revert-widget", "develop")
        r.checkout("reapply-widget", new=True)
        r.git("revert", "--no-edit", r.git("rev-parse", "revert-widget"))
        self.real_merge(7, "feat: widget again", "reapply-widget", "develop")
        self.promote("v0.3.0")
        result = self.build("v0.3.0")
        self.assertEqual(self.groups(result), {"Features": [7], "Reverts": [6]})
        self.assertEqual(self.kept_out(result), ([], []))

    def test_a_direct_commit_that_reapplies_a_reverted_squash_is_listed(self) -> None:
        # D6: a commit that descends from #5's squash re-applies its change rather than copying
        # it, so it is a direct commit of the release that brings the change back, not #5 again.
        r = self.repo
        self.squash(5, "feat: widget", {"w.py": "W = 1\n"})
        self.promote("v0.2.0")
        r.checkout("develop")
        r.git("rm", "-q", "w.py")
        s6 = r.commit("revert: widget (#6)\n\n* revert: widget", DEV, GH)
        self.prs.append(rest_pr(6, "revert: widget", s6))
        r.write("w.py", "W = 1\n")
        r.commit("restore the widget")
        self.promote("v0.3.0")
        result = self.build("v0.3.0")
        self.assertEqual(self.groups(result), {"Reverts": [6]})
        self.assertEqual(self.direct(result), ["restore the widget"])
        self.assertEqual(self.kept_out(result), ([], []))

    def test_a_cherry_pick_that_reapplies_a_reverted_squash_is_listed(self) -> None:
        # D6 on the trailer: git cherry-pick -x names #5's squash, which the pick descends from,
        # so the pick re-applies it rather than copying it and is listed as a direct commit.
        r = self.repo
        s5 = self.squash(5, "feat: widget", {"w.py": "W = 1\n"})
        self.promote("v0.2.0")
        r.checkout("develop")
        r.git("rm", "-q", "w.py")
        s6 = r.commit("revert: widget (#6)\n\n* revert: widget", DEV, GH)
        self.prs.append(rest_pr(6, "revert: widget", s6))
        again = r.pick(s5, "-x")
        self.promote("v0.3.0")
        result = self.build("v0.3.0")
        self.assertEqual(self.groups(result), {"Reverts": [6]})
        self.assertEqual(self.direct(result), ["feat: widget (#5)"])
        self.assertEqual(self.kept_out(result), ([], []))
        self.assertIn(f"- feat: widget (#5) ({again[:7]})", result.render())

    def test_a_direct_commit_that_reapplies_a_reverted_real_merge_is_listed(self) -> None:
        # D6 for a merge: the direct commit has the patch-id of #5's merge, which it descends
        # from, so it re-applies the change that #6 reverted and is listed as a direct commit.
        r = self.repo
        self.branch_commits("widget", [("add widget", {"w.py": "W = 1\n"})])
        m5 = self.real_merge(5, "feat: widget", "widget", "develop")
        self.promote("v0.2.0")
        r.checkout("develop")
        r.checkout("revert-5", new=True)
        r.git("revert", "--no-edit", "-m", "1", m5)
        self.real_merge(6, "revert: widget", "revert-5", "develop")
        r.write("w.py", "W = 1\n")
        r.commit("restore the widget")
        self.promote("v0.3.0")
        result = self.build("v0.3.0")
        self.assertEqual(self.groups(result), {"Reverts": [6]})
        self.assertEqual(self.direct(result), ["restore the widget"])
        self.assertEqual(self.kept_out(result), ([], []))

    def test_the_warning_on_a_reapplication_ending_in_a_number_names_what_it_reapplies(self) -> None:
        # A direct commit ending in (#5) that re-applies #5's change, found by its trailer or by
        # its patch-id, is no copy under D6; its warning names the commit whose change it re-applies.
        r = self.repo
        s5 = self.squash(5, "feat: widget", {"w.py": "W = 1\n"})
        self.promote("v0.2.0")
        r.checkout("develop")
        r.git("rm", "-q", "w.py")
        s6 = r.commit("revert: widget (#6)\n\n* revert: widget", DEV, GH)
        self.prs.append(rest_pr(6, "revert: widget", s6))
        by_trailer = r.pick(s5, "-x")
        r.git("rm", "-q", "w.py")
        s7 = r.commit("revert: widget again (#7)\n\n* revert: widget again", DEV, GH)
        self.prs.append(rest_pr(7, "revert: widget again", s7))
        r.write("w.py", "W = 1\n")
        by_patch_id = r.commit("feat: widget (#5)")
        self.promote("v0.3.0")
        result = self.build("v0.3.0")
        self.assertEqual(self.groups(result), {"Reverts": [6, 7]})
        self.assertEqual(self.direct(result), ["feat: widget (#5)", "feat: widget (#5)"])
        self.assertEqual(
            result.warnings,
            [
                f"{sha[:10]} ends in (#5) but re-applies the change of #5's commit {s5[:10]}, from which it "
                "descends, rather than copying it; listed as a direct commit"
                for sha in (by_trailer, by_patch_id)
            ],
        )

    def test_a_branch_merged_by_hand_into_main_and_by_pull_request_into_develop_is_listed_once(self) -> None:
        # D6: the merge's own commit, reached only through its second parent, is not a copy
        # that precedes it, so it stays the pull request's.
        r = self.repo
        r.checkout("main")
        self.branch_commits("fix-x", [("fix: x", {"x.py": "fixed\n"})])
        self.real_merge(2, "fix: x", "fix-x", "develop")
        r.checkout("main")
        r.merge("fix-x", "Merge branch 'fix-x' into main")
        r.tag("v0.1.1")
        hotfix = self.build("v0.1.1")
        self.assertEqual(self.groups(hotfix), {"Bug fixes": [2]})
        self.assertEqual(self.direct(hotfix), [])
        self.promote("v0.2.0")
        later = self.build("v0.2.0")
        self.assertEqual(self.groups(later), {})
        self.assertEqual(self.kept_out(later), ([], [2]))

    def test_every_pick_onto_the_release_line_is_listed_once(self) -> None:
        # Ruling 9b, with D6 and D8 narrowed: a copy made on the release line is never in the
        # history of what it copies, so each pull request picked there, in every way a pick
        # is made, is listed in the hotfix and left out when the promotion ships it.
        r = self.repo
        s11 = self.squash(11, "fix: squash picked by patch-id", {"p11.txt": "11\n"})
        s12 = self.squash(12, "fix: squash picked with its trailer", {"p12.txt": "12\n"})
        self.branch_commits("b2", [("two: first", {"p2a.txt": "2\n"}), ("two: second", {"p2b.txt": "2\n"})])
        m2 = self.real_merge(2, "fix: merge picked with -m 1", "b2", "develop")
        self.branch_commits("b4", [("four: first", {"p4a.txt": "4\n"}), ("four: second", {"p4b.txt": "4\n"})])
        m4 = self.real_merge(4, "fix: merge picked with -x -m 1", "b4", "develop")
        e3a, e3b = self.branch_commits("b3", [("three: first", {"p3a.txt": "3\n"}),
                                              ("three: second", {"p3b.txt": "3\n"})])
        self.real_merge(3, "fix: merge picked commit by commit", "b3", "develop")
        (e5,) = self.branch_commits("b5", [("five: only", {"p5.txt": "5\n"})])
        self.real_merge(5, "fix: one-commit merge picked by its commit", "b5", "develop")
        s6 = self.squash(6, "fix: squash picked onto a hotfix merged for real", {"p6.txt": "6\n"})
        r.checkout("main")
        r.pick(s11)
        r.pick(s12, "-x")
        r.pick(m2, "-m", "1")
        r.pick(m4, "-x", "-m", "1")
        r.pick(e3a)
        r.pick(e3b)
        r.pick(e5)
        r.checkout("hotfix-six", new=True)
        r.pick(s6)
        self.real_merge(9, "fix: ship six early", "hotfix-six", "main", base="main")
        r.tag("v0.1.1")
        hotfix = self.build("v0.1.1")
        self.assertEqual(self.groups(hotfix), {"Bug fixes": [2, 4, 5, 9, 11, 12]})
        self.assertEqual(self.direct(hotfix), ["three: first", "three: second"])
        self.promote("v0.2.0")
        later = self.build("v0.2.0")
        self.assertEqual(self.groups(later), {})
        self.assertEqual(self.kept_out(later), ([], [2, 3, 4, 5, 6, 11, 12]))
        self.assertEqual(self.direct(later), [])

    def test_a_colour_configuration_hides_no_patch_id(self) -> None:
        # color.diff=always outranks color.ui=false; a coloured diff gives git patch-id nothing.
        r = self.repo
        r.git("config", "color.diff", "always")
        s11 = self.squash(11, "fix: ensure the prebuilt is present", {"ci.sh": "prebuilt\n"})
        self.branch_commits("parser", [("parser: edge case", {"a.py": "A = 2\n"})])
        merge = self.real_merge(2, "fix: parser edge cases", "parser", "develop")
        r.checkout("main")
        r.pick(s11)
        r.pick(merge, "-m", "1")
        r.tag("v0.1.1")
        hotfix = self.build("v0.1.1")
        self.assertEqual(self.groups(hotfix), {"Bug fixes": [2, 11]})
        self.assertEqual([e.routes for e in hotfix.groups["Bug fixes"]], [["cherry-pick (patch-id)"]] * 2)

    def test_a_real_merge_picked_only_in_part_is_listed_when_it_ships(self) -> None:
        e1, _ = self.branch_commits("exporter", [("exporter: module", {"d.py": "D = 1\n"}),
                                                 ("exporter: wiring", {"e.py": "E = 1\n"})])
        self.real_merge(3, "feat: exporter", "exporter", "develop")
        self.repo.checkout("main")
        self.repo.pick(e1)
        self.repo.tag("v0.1.1")
        self.promote("v0.2.0")
        later = self.build("v0.2.0")
        self.assertEqual(self.groups(later), {"Features": [3]})

    def test_a_patch_id_shared_by_two_pull_requests_goes_to_the_lowest_number(self) -> None:
        # D6: the same change merged as #3 into develop and as #8 into a maintenance branch;
        # a copy of #8's commit on the release line is attributed to #3.
        r = self.repo
        s3 = self.squash(3, "fix: guard the parser", {"guard.txt": "guard\n"})
        r.checkout("main")
        r.checkout("maintenance", new=True)
        s8 = self.squash(8, "fix: guard the parser on the 0.1 line", {"guard.txt": "guard\n"}, base="maintenance")
        r.checkout("main")
        r.pick(s8)
        r.tag("v0.1.1")
        hotfix = self.build("v0.1.1")
        self.assertEqual(self.groups(hotfix), {"Bug fixes": [3]})
        self.assertEqual(hotfix.groups["Bug fixes"][0].routes, ["cherry-pick (patch-id)"])
        self.assertEqual(hotfix.groups["Bug fixes"][0].originals, [s3])


# --------------------------------------------------------------------------- #
# R3: carriers
# --------------------------------------------------------------------------- #


class CarrierTests(Fixture):
    def test_promotions_and_back_merges_are_carriers_and_the_rest_is_listed(self) -> None:
        r = self.repo
        r.write("README.md", "# example\n")
        r.write("VERSION.txt", "1.0.0\n")
        root = r.commit("chore: initial commit")
        r.checkout("develop", new=True)
        self.squash(1, "feat: first", {"one.py": "1\n"})
        r.write("tool.cfg", "x = 1\n")
        lone = r.commit("tune the tool")  # a promotion that carries it must not swallow it (D7)
        # #2, a release promotion made as a pull request from develop into main
        self.real_merge(2, "Release v1.0.0", "develop", "main", titled=False, base="main", head="develop")
        r.tag("v1.0.0")
        first = self.build("v1.0.0")
        self.assertEqual(self.groups(first), {"Features": [1]})
        self.assertEqual(self.direct(first), ["chore: initial commit", "tune the tool"])
        self.assertEqual(self.kept_out(first), ([2], []))
        self.assertIn("carrier #2's merge: tree equals the automatic merge", self.bookkeeping(first)["Merge pull request #2 from example/develop"])
        self.assertIn(f"({lone[:7]})", first.render())
        self.assertIn(f"({root[:7]})", first.render())

        # #3, a back-merge from main; #4, a back-merge-vX.Y.Z head branch
        r.checkout("develop")
        self.real_merge(3, "Back-merge main into develop", "main", "develop", titled=False, head="main")
        r.checkout("main")
        r.checkout("back-merge-v1.0.0", new=True)
        r.write("VERSION.txt", "1.0.1-dev\n")
        r.commit("chore: open 1.0.1-dev dev cycle")
        self.real_merge(4, "chore: back-merge v1.0.0", "back-merge-v1.0.0", "develop", head="back-merge-v1.0.0")
        # #5, a feature pull request into main (cogrind-workshop #1), merged at the default title
        r.checkout("main")
        self.branch_commits("ci-node24-action-pins", [("ci: bump action pins to Node 24", {"ci.yml": "node: 24\n"})])
        self.real_merge(5, "ci: bump action pins to Node 24", "ci-node24-action-pins", "main", titled=False, base="main")
        r.checkout("develop")
        # #6, from a fork whose head branch is named main; #7, from here, head back-merge-notes
        self.squash(6, "fix: typo from a fork", {"typo.md": "fixed\n"}, head="main", fork=True)
        self.squash(7, "docs: notes on back-merging", {"notes.md": "notes\n"}, head="back-merge-notes")
        r.checkout("main")
        r.merge("develop", "Release: develop → main for v1.1.0")
        r.tag("v1.1.0")
        later = self.build("v1.1.0")
        self.assertEqual(self.groups(later), {"Bug fixes": [6], "Docs": [7], "Maintenance": [5]})
        self.assertEqual(self.kept_out(later), ([3, 4], []))
        self.assertIn("- Bump action pins to Node 24 (#5)", later.render())
        # the carriers' own commit is examined on its own, and is bookkeeping by its content
        self.assertIn("chore: open 1.0.1-dev dev cycle", self.bookkeeping(later))
        self.assertEqual(self.direct(later), [])

    def test_a_carrier_merged_by_squash_is_left_out_with_a_warning(self) -> None:
        r = self.repo
        r.write("README.md", "# example\n")
        r.commit("chore: initial commit")
        r.write("app.py", "print('x')\n")
        r.commit("Release everything (#9)", DEV, GH)
        self.prs.append(rest_pr(9, "Release everything", r.head(), base="main", head="develop"))
        r.tag("v0.1.0")
        result = self.build("v0.1.0")
        self.assertEqual(self.groups(result), {})
        self.assertEqual(self.kept_out(result), ([9], []))
        self.assertTrue(any("squash merge of carrier pull request #9" in w for w in result.warnings))
        self.assertEqual(self.direct(result), ["chore: initial commit"])

    def test_carrier_heads_and_forks(self) -> None:
        prs = {
            p.number: p
            for p in (
                gc.pull_request_from_rest(o)
                for o in (
                    rest_pr(1, "a", "1" * 40, head="develop", base="main"),
                    rest_pr(2, "b", "2" * 40, head="main"),
                    rest_pr(3, "c", "3" * 40, head="back-merge-v1.2.3"),
                    rest_pr(4, "d", "4" * 40, head="back-merge-notes"),
                    rest_pr(5, "e", "5" * 40, head="main", fork=True),
                    rest_pr(6, "f", "6" * 40, head="feature", base="main"),
                    rest_pr(7, "g", "7" * 40, head="back-merge-v1.2"),
                )
            )
        }
        r = self.repo
        r.write("README.md", "x\n")
        r.commit("init")
        history = gc.History(gc.Git(r.path), prs)
        self.assertEqual([n for n in sorted(prs) if history.is_carrier(n)], [1, 2, 3])

    def test_a_carriers_merge_with_an_edit_of_its_own_is_listed_with_a_warning(self) -> None:
        # R3, D10: the carrier is left out, and its merge, which differs from the automatic merge,
        # is a direct commit.
        r = self.repo
        r.write("README.md", "x\n")
        r.commit("chore: initial commit")
        r.checkout("develop", new=True)
        self.squash(1, "feat: first", {"one.py": "1\n"})
        r.checkout("main")
        r.git("merge", "-q", "--no-ff", "--no-commit", "develop")
        r.write("README.md", "x, edited inside the promotion\n")
        carrier = r.commit("Merge pull request #2 from example/develop\n\nRelease v0.1.0", committer=GH)
        self.prs.append(rest_pr(2, "Release v0.1.0", carrier, base="main", head="develop"))
        r.tag("v0.1.0")
        result = self.build("v0.1.0")
        self.assertEqual(self.groups(result), {"Features": [1]})
        self.assertEqual(self.kept_out(result), ([2], []))
        self.assertEqual(self.direct(result), ["chore: initial commit", "Merge pull request #2 from example/develop"])
        self.assertEqual(result.bookkeeping, [])
        self.assertTrue(any(w.startswith(f"{carrier[:10]} carrier #2's merge differs from the automatic merge: "
                                         "README.md | 2 +-") for w in result.warnings))

    def test_the_job_summary_reports_what_it_left_out(self) -> None:
        r = self.repo
        r.write("README.md", "x\n")
        r.commit("chore: initial commit")
        r.checkout("develop", new=True)
        self.squash(1, "feat: first", {"one.py": "1\n"})
        carrier = self.real_merge(2, "Release v0.1.0", "develop", "main", titled=False, base="main", head="develop")
        r.tag("v0.1.0")
        summary = self.tmp / "summary.md"
        os.environ["GITHUB_STEP_SUMMARY"] = str(summary)
        code, _, err = self.run_main("--mode=generate", "--tag", "v0.1.0", "--repo", str(r.path))
        self.assertEqual(code, 0, err)
        self.assertIn(f"### Left out\n\n- #2: carrier (head develop), merge at GitHub's default title {carrier[:10]}\n",
                      summary.read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- #
# R5: bookkeeping and direct commits
# --------------------------------------------------------------------------- #


class BookkeepingTests(Fixture):
    def test_bookkeeping_is_recognised_by_content(self) -> None:
        r = self.repo
        r.write("CHANGELOG.md", "# Changelog\n\n## [Unreleased]\n")
        r.commit("docs: start the changelog")  # a root commit that adds only CHANGELOG.md
        r.write("pyproject.toml", PYPROJECT.format(version="0.1.0.dev0", spec=">=2.31"))
        r.write("uv.lock", UVLOCK.format(version="0.1.0.dev0", spec=">=2.31"))
        r.commit("chore: scaffold the python app")
        r.write("pyproject.toml", PYPROJECT.format(version="0.1.0", spec=">=2.31"))
        r.write("uv.lock", UVLOCK.format(version="0.1.0", spec=">=2.31"))
        r.commit("release v0.1.0 (python)")
        r.write("web/package.json", PACKAGE_JSON.format(version="0.1.0"))  # not at the root: never a version file
        r.commit("chore: a nested web app")
        r.write("web/package.json", PACKAGE_JSON.format(version="0.1.1"))
        r.commit("bump the nested version")
        r.write("package.json", PACKAGE_JSON.format(version="0.1.0"))
        r.write("package-lock.json", PACKAGE_LOCK.format(version="0.1.0"))
        r.commit("chore: scaffold the web app")
        r.write("package.json", PACKAGE_JSON.format(version="0.2.0"))
        r.write("package-lock.json", PACKAGE_LOCK.format(version="0.2.0"))
        r.commit("release v0.2.0 (node)")
        r.write("Cargo.toml", CARGO_TOML.format(version="0.1.0"))
        r.write("Cargo.lock", CARGO_LOCK.format(version="0.1.0"))
        r.commit("chore: scaffold the rust crate")
        r.write("Cargo.toml", CARGO_TOML.format(version="0.3.0"))
        r.write("Cargo.lock", CARGO_LOCK.format(version="0.3.0"))
        r.commit("release v0.3.0 (rust)")
        r.write("VERSION.txt", "1.0.0-dev\n")
        r.commit("chore: add VERSION.txt")
        r.write("VERSION.txt", "1.0.0\n")
        r.append("CHANGELOG.md", "\nbumped\n")
        r.commit("release v1.0.0 (text), with the changelog")
        r.append("CHANGELOG.md", "\n## [v1.0.0] - 2026-09-17\n\n- entries\n")
        r.commit("docs(changelog): v1.0.0 [skip ci]", BOT, BOT)
        r.commit("chore: nothing at all", empty=True)
        r.write("pyproject.toml", PYPROJECT.format(version="0.1.0", spec=">=2.31,<3"))
        r.write("uv.lock", UVLOCK.format(version="0.1.0", spec=">=2.31,<3"))
        r.commit("build: cap requests below 3")
        r.checkout("side", new=True)
        r.write("f.py", "F = 1\n")
        r.commit("side: add f")
        r.checkout("main")
        r.merge("side", "Merge branch 'side'")  # clean
        r.checkout("edit", new=True)
        r.write("g.py", "G = 1\n")
        r.commit("edit: add g")
        r.checkout("main")
        r.git("merge", "-q", "--no-ff", "--no-commit", "edit")
        r.write("f.py", "F = 2  # changed inside the merge\n")
        r.git("add", "-A")
        edited = r.commit("Merge branch 'edit' with an edit of its own")
        r.tag("v1.0.0")

        result = self.build("v1.0.0")
        books = self.bookkeeping(result)
        self.assertTrue(books["docs: start the changelog"].startswith("changelog only"))
        self.assertEqual(books["release v0.1.0 (python)"],
                         "version only: pyproject.toml 0.1.0.dev0 -> 0.1.0; uv.lock own entry")
        self.assertEqual(books["release v0.2.0 (node)"],
                         "version only: package-lock.json 0.1.0 -> 0.2.0; package.json 0.1.0 -> 0.2.0")
        self.assertEqual(books["release v0.3.0 (rust)"],
                         "version only: Cargo.lock own entry; Cargo.toml 0.1.0 -> 0.3.0")
        self.assertEqual(books["release v1.0.0 (text), with the changelog"],
                         "version only: VERSION.txt 1.0.0-dev -> 1.0.0; CHANGELOG.md")
        self.assertTrue(books["docs(changelog): v1.0.0 [skip ci]"].startswith("changelog only"))
        self.assertEqual(books["chore: nothing at all"], "changes nothing: an empty commit")
        self.assertTrue(books["Merge branch 'side'"].startswith("merge: tree equals the automatic merge"))
        self.assertEqual(len(books), 8)
        self.assertEqual(
            self.direct(result),
            [
                "chore: scaffold the python app",
                "chore: a nested web app",
                "bump the nested version",
                "chore: scaffold the web app",
                "chore: scaffold the rust crate",
                "chore: add VERSION.txt",
                "build: cap requests below 3",
                "side: add f",
                "edit: add g",
                "Merge branch 'edit' with an edit of its own",
            ],
        )
        pin = next(d for d in result.direct if d.subject == "build: cap requests below 3")
        self.assertIn("a changed line is not a version line", pin.note)
        merge = next(d for d in result.direct if d.sha == edited)
        self.assertTrue(merge.merge)
        self.assertIn("differs from the automatic merge: f.py | 2 +-", merge.note)
        self.assertTrue(any(w.startswith(edited[:10]) and "f.py | 2 +-" in w for w in result.warnings))

    def test_a_version_file_added_or_another_value_changed_is_not_bookkeeping(self) -> None:
        r = self.repo
        r.write("README.md", "x\n")
        r.commit("init")
        r.write("pyproject.toml", PYPROJECT.format(version="0.1.0", spec=">=2.31"))
        r.commit("add the manifest")  # added: never version-only
        r.write("pyproject.toml", PYPROJECT.format(version="0.1.1", spec=">=2.31").replace("A synthetic app", "Renamed"))
        r.commit("bump, and a new description")
        r.write("uv.lock", UVLOCK.format(version="0.1.1", spec=">=2.31"))
        r.commit("add the lockfile")
        text = UVLOCK.format(version="0.1.1", spec=">=2.31").replace('version = "2.32.3"', 'version = "2.32.4"')
        r.write("uv.lock", text)
        r.commit("a dependency's version line")  # a version line, but not the project's own
        r.write("VERSION.txt", "0.1.1\n")
        r.commit("add VERSION.txt")
        (r.path / "VERSION.txt").unlink()
        r.commit("drop VERSION.txt")  # deleted: never version-only (D12)
        r.tag("v0.1.0")
        result = self.build("v0.1.0")
        self.assertEqual(
            self.direct(result),
            ["init", "add the manifest", "bump, and a new description", "add the lockfile", "a dependency's version line",
             "add VERSION.txt", "drop VERSION.txt"],
        )
        notes = {d.subject: d.note for d in result.direct}
        self.assertEqual(notes["drop VERSION.txt"], "changes VERSION.txt")
        self.assertEqual(notes["bump, and a new description"], "pyproject.toml: a changed line is not a version line")
        self.assertEqual(notes["a dependency's version line"], "uv.lock: a value other than the project's own version changed")

    def conflicting_branches(self) -> tuple[str, str]:
        """main and a, each editing the same line of f.txt: (main's tip, a's tip)."""
        r = self.repo
        r.write("f.txt", "base\n")
        r.commit("init")
        r.checkout("a", new=True)
        r.write("f.txt", "from a\n")
        side = r.commit("a: edit f")
        r.checkout("main")
        r.write("f.txt", "from main\n")
        return r.commit("main: edit f"), side

    def test_a_merge_resolving_a_conflict_is_a_direct_commit(self) -> None:
        # D15: the automatic merge conflicts, so the merge is listed with a warning.
        r = self.repo
        self.conflicting_branches()
        with self.assertRaises(AssertionError):  # git merge stops on the conflict
            r.git("merge", "-q", "--no-ff", "a")
        r.write("f.txt", "from main, and from a\n")
        resolved = r.commit("Merge a, resolved")
        r.tag("v0.1.0")
        result = self.build("v0.1.0")
        merge = next(d for d in result.direct if d.sha == resolved)
        self.assertTrue(merge.merge)
        self.assertIn("automatic merge conflicts in f.txt; differs from the automatic merge: f.txt | 6 +-----", merge.note)
        self.assertTrue(any(w.startswith(resolved[:10]) for w in result.warnings))
        self.assertEqual(result.bookkeeping, [])

    def test_a_conflicted_automatic_merge_never_equals_the_merge(self) -> None:
        # D15: a merge committed with the automatic merge's own tree, conflict markers and all,
        # is still not bookkeeping.
        r = self.repo
        first, side = self.conflicting_branches()
        p = gc.Git(r.path).run("merge-tree", "--write-tree", first, side, check=False)
        self.assertEqual(p.returncode, 1)
        markers = r.git("commit-tree", p.stdout.splitlines()[0], "-p", first, "-p", side, "-m", "Merge a, markers and all")
        r.git("reset", "-q", "--hard", markers)
        r.tag("v0.1.0")
        result = self.build("v0.1.0")
        merge = next(d for d in result.direct if d.sha == markers)
        self.assertIn("automatic merge conflicts in f.txt", merge.note)
        self.assertIn("the merge commits that conflicted result, conflict markers and all", merge.note)
        self.assertEqual(result.bookkeeping, [])

    def test_a_merge_of_more_than_two_parents_is_never_bookkeeping(self) -> None:
        # R5: an octopus merge is listed, with a warning.
        r = self.repo
        r.write("README.md", "x\n")
        r.commit("init")
        for name in ("b1", "b2"):
            r.checkout("main")
            r.checkout(name, new=True)
            r.write(f"{name}.txt", f"{name}\n")
            r.commit(f"{name}: add")
        r.checkout("main")
        r.git("merge", "-q", "--no-ff", "b1", "b2", "-m", "Merge b1 and b2")
        octopus = r.head()
        r.tag("v0.1.0")
        result = self.build("v0.1.0")
        merge = next(d for d in result.direct if d.sha == octopus)
        self.assertEqual(merge.note, "3-parent merge: no automatic merge to compare with")
        self.assertTrue(any(w.startswith(octopus[:10]) for w in result.warnings))
        self.assertEqual(result.bookkeeping, [])


# --------------------------------------------------------------------------- #
# R6 and R7: titles, groups and breaking changes
# --------------------------------------------------------------------------- #


class GroupTests(Fixture):
    def setUp(self) -> None:
        super().setUp()
        self.repo.write("README.md", "x\n")
        self.repo.commit("chore: initial commit")
        self.repo.checkout("develop", new=True)

    def test_every_type_and_the_titles_without_one(self) -> None:
        titles = [
            "feat: a feature", "fix: a fix", "perf: faster", "refactor: tidier", "docs: a guide", "test: more tests",
            "revert: undo a thing", "build: a build change", "chore: a chore", "ci: a workflow", "style: a format",
            "FEAT: in capitals", "feat(api): with a scope", "tools: an unknown type", "no type at all",
            'Revert "feat: a feature"', "fix:no blank after the colon",
        ]
        for n, title in enumerate(titles, start=1):
            self.squash(n, title, {f"f{n}.txt": f"{n}\n"})
        self.repo.tag("v0.1.0")
        result = self.build("v0.1.0")
        self.assertEqual(
            result.render().split("\n\n### Direct commits")[0],
            textwrap.dedent("""\
                ### Features

                - A feature (#1)
                - In capitals (#12)
                - With a scope (#13)

                ### Bug fixes

                - A fix (#2)

                ### Performance

                - Faster (#3)

                ### Refactor

                - Tidier (#4)

                ### Docs

                - A guide (#5)

                ### Tests

                - More tests (#6)

                ### Reverts

                - Undo a thing (#7)

                ### Maintenance

                - A build change (#8)
                - A chore (#9)
                - A workflow (#10)
                - A format (#11)

                ### Other changes

                - Tools: an unknown type (#14)
                - No type at all (#15)
                - Revert "feat: a feature" (#16)
                - Fix:no blank after the colon (#17)"""),
        )

    def test_breaking_changes_by_bang_footer_branch_commit_and_body(self) -> None:
        r = self.repo
        self.squash(1, "feat!: rename the greeting API", {"a.py": "1\n"})
        self.squash(2, "fix: stricter input", {"b.py": "2\n"}, message_body="* stricter\n\nBREAKING CHANGE: rejects empty names")
        self.branch_commits("report", [("report: JSON output\n\nBREAKING-CHANGE: report() returns JSON text", {"r.py": "3\n"}),
                                       ("report: tests", {"t.py": "3\n"})])
        self.real_merge(3, "feat: report command", "report", "develop")
        self.squash(4, "refactor: new config format", {"c.py": "4\n"}, body="Notes.\n\nBREAKING CHANGE: the old format is gone")
        self.squash(5, "fix: not breaking", {"d.py": "5\n"},
                    message_body="mentions a breaking change: in prose\n  BREAKING CHANGE: indented, so not a footer",
                    body="breaking change: lower case")
        r.tag("v0.1.0")
        result = self.build("v0.1.0")
        self.assertEqual(self.groups(result), {"Breaking changes": [1, 2, 3, 4], "Bug fixes": [5]})
        reasons = {e.number: e.breaking for e in result.groups["Breaking changes"]}
        self.assertEqual(reasons[1], ["! in the title"])
        self.assertEqual(reasons[2], ["a BREAKING CHANGE footer in a commit message"])
        self.assertEqual(reasons[3], ["a BREAKING CHANGE footer in a commit message"])
        self.assertEqual(reasons[4], ["a BREAKING CHANGE footer in the pull request's body"])
        self.assertIn("### Breaking changes\n\n- Rename the greeting API (#1)\n- Stricter input (#2)", result.render())
        self.assertNotIn("### Features", result.render())  # listed once, under Breaking changes only

    def test_a_major_version_that_lists_nothing_breaking_is_reported(self) -> None:
        r = self.repo
        self.squash(1, "feat: one", {"a.py": "1\n"})
        r.tag("v1.0.0")
        self.assertFalse(any("major" in w for w in self.build("v1.0.0").warnings))  # never for a first release
        self.squash(2, "feat: two", {"b.py": "2\n"})
        r.tag("v2.0.0")
        self.assertIn("v2.0.0 raises the major version and lists no breaking change", self.build("v2.0.0").warnings)
        self.squash(3, "feat!: three", {"c.py": "3\n"})
        r.tag("v3.0.0")
        self.assertFalse(any("major" in w for w in self.build("v3.0.0").warnings))


# --------------------------------------------------------------------------- #
# The measurement's two synthetic histories (tests/acceptance/evidence/build_synthetic.py)
# --------------------------------------------------------------------------- #


class SyntheticHistoryTests(Fixture):
    def set_version(self, version: str, spec: str) -> None:
        self.repo.write("pyproject.toml", PYPROJECT.format(version=version, spec=spec))
        self.repo.write("uv.lock", UVLOCK.format(version=version, spec=spec))

    def test_main_scenario(self) -> None:
        r, spec = self.repo, ">=2.31"
        r.write("CHANGELOG.md", "# Changelog\n\n## [Unreleased]\n")
        r.commit("docs: start the changelog")
        r.checkout("develop", new=True)
        self.set_version("0.1.0.dev0", spec)
        self.squash(1, "chore: scaffold the project", {"src/app.py": "def greet():\n    return 'hello'\n"})
        self.squash(2, "feat: greet by name", {"src/app.py": "def greet(name='world'):\n    return f'hello {name}'\n"})
        r.checkout("feature/report", new=True)
        r.write("src/report.py", "def report():\n    return 'report'\n")
        r.commit("report: skeleton")
        r.checkout("develop")
        self.squash(4, "docs: usage guide", {"docs/usage.md": "# Usage\n"})
        r.checkout("feature/report")
        r.merge("develop", "Merge branch 'develop' into feature/report")
        r.write("src/report.py", "import json\n\ndef report():\n    return json.dumps({'report': True})\n")
        r.commit("report: JSON output\n\nBREAKING CHANGE: report() now returns JSON text.")
        r.write("tests/test_report.py", "def test_report():\n    assert True\n")
        r.commit("report: tests")
        self.real_merge(3, "feat: report command", "feature/report", "develop", body="Adds the report command.")
        r.checkout("main")
        r.merge("develop", "Release: develop → main for v0.1.0")
        r.checkout("develop")
        six = self.squash(6, "fix: survive unicode names", {"src/unicode.py": "def safe(name):\n    return name\n"})
        r.checkout("main")
        r.pick(six)
        self.set_version("0.1.0", spec)
        r.commit("release v0.1.0")
        r.tag("v0.1.0")
        r.append("CHANGELOG.md", "\n## [v0.1.0]\n\n- entries\n")
        r.commit("docs(changelog): v0.1.0 [skip ci]", BOT, BOT)
        self.real_merge(8, "Back-merge main into develop", "main", "develop", titled=False, head="main")
        self.set_version("0.1.1.dev0", spec)
        r.commit("chore: open 0.1.1.dev0 dev cycle")
        self.branch_commits("fix-typo", [("correct the greeting typo",
                                          {"src/app.py": "def greet(name='world'):\n    return f'Hello, {name}'\n"})])
        self.real_merge(5, "fix: correct the greeting typo", "fix-typo", "develop", titled=False)
        self.squash(7, "feat!: rename the greeting API",
                    {"src/app.py": "def salute(name='world'):\n    return f'Hello, {name}'\n"})
        self.set_version("0.1.1.dev0", ">=2.31,<3")
        pin = r.commit("build: cap requests below 3")
        r.checkout("main")
        r.merge("develop", "Release: develop → main for v0.2.0")
        self.set_version("0.2.0", ">=2.31,<3")
        r.commit("release v0.2.0")
        r.tag("v0.2.0")

        first = self.build("v0.1.0")
        self.assertEqual(self.groups(first), {"Breaking changes": [3], "Features": [2], "Bug fixes": [6],
                                              "Docs": [4], "Maintenance": [1]})
        self.assertEqual((self.direct(first), self.kept_out(first)), ([], ([], [])))
        self.assertEqual(
            first.render(),
            "### Breaking changes\n\n- Report command (#3)\n\n### Features\n\n- Greet by name (#2)\n\n"
            "### Bug fixes\n\n- Survive unicode names (#6)\n\n### Docs\n\n- Usage guide (#4)\n\n"
            "### Maintenance\n\n- Scaffold the project (#1)",
        )
        second = self.build("v0.2.0")
        self.assertEqual(self.groups(second), {"Breaking changes": [7], "Bug fixes": [5]})
        self.assertEqual(self.direct(second), ["build: cap requests below 3"])
        self.assertEqual(self.kept_out(second), ([8], [6]))
        self.assertEqual(
            second.render(),
            "### Breaking changes\n\n- Rename the greeting API (#7)\n\n### Bug fixes\n\n- Correct the greeting typo (#5)"
            f"\n\n### Direct commits\n\n- build: cap requests below 3 ({pin[:7]})",
        )

    def test_extra_scenario_with_ruling_9b(self) -> None:
        r, spec = self.repo, ">=2.31"
        r.write("CHANGELOG.md", "# Changelog\n")
        r.commit("docs: start the changelog")
        r.checkout("develop", new=True)
        self.set_version("1.0.0.dev0", spec)
        self.squash(1, "chore: scaffold", {"src/a.py": "A = 1\n", "src/b.py": "B = 1\n"})
        r.checkout("main")
        r.merge("develop", "Promote develop for v1.0.0")
        r.checkout("develop")
        self.branch_commits("parser", [("parser: first edge case", {"src/a.py": "A = 2\n"}),
                                       ("parser: second edge case", {"src/c.py": "C = 1\n"})])
        m2 = self.real_merge(2, "fix: parser edge cases", "parser", "develop")
        e1, e2 = self.branch_commits("exporter", [("exporter: module", {"src/d.py": "D = 1\n"}),
                                                  ("exporter: wiring", {"src/e.py": "E = 1\n"})])
        self.real_merge(3, "feat: exporter", "exporter", "develop")
        r.checkout("side", new=True)
        r.write("src/f.py", "F = 1\n")
        side = r.commit("side: add f")
        r.checkout("develop")
        r.git("merge", "-q", "--no-ff", "--no-commit", "side")
        r.write("src/b.py", "B = 2  # changed inside the merge\n")
        r.git("add", "-A")
        edited = r.commit("Merge branch 'side' into develop")
        r.write("src/g.py", "G = 1\n")
        tidy = r.commit("fix: tidy g (#99)")
        r.checkout("main")
        r.pick(m2, "-m", "1")
        p1, p2 = r.pick(e1), r.pick(e2)
        self.set_version("1.0.0", spec)
        r.commit("release v1.0.0")
        r.tag("v1.0.0")
        r.merge("develop", "Promote develop for v1.1.0")
        self.set_version("1.1.0", spec)
        r.commit("release v1.1.0")
        r.tag("v1.1.0")

        first = self.build("v1.0.0")
        self.assertEqual(
            first.render(),
            "### Bug fixes\n\n- Parser edge cases (#2)\n\n### Maintenance\n\n- Scaffold (#1)\n\n"
            f"### Direct commits\n\n- exporter: module ({p1[:7]})\n- exporter: wiring ({p2[:7]})",
        )
        second = self.build("v1.1.0")
        self.assertEqual(self.kept_out(second), ([], [2, 3]))  # the measurement listed #3 again; ruling 9b does not
        self.assertEqual(
            second.render(),
            f"### Direct commits\n\n- side: add f ({side[:7]})\n- Merge branch 'side' into develop ({edited[:7]})\n"
            f"- fix: tidy g (#99) ({tidy[:7]})",
        )
        self.assertEqual(len(second.warnings), 2)
        self.assertIn("differs from the automatic merge: src/b.py | 2 +-", second.warnings[0])
        self.assertIn("ends in (#99)", second.warnings[1])


# --------------------------------------------------------------------------- #
# The Highlights paragraph
# --------------------------------------------------------------------------- #


class HighlightsInputTests(unittest.TestCase):
    def test_titles_first_then_the_bodies_sharing_what_remains(self) -> None:
        entries = [("#1", "#1 feat: short", "a short body"), ("#2", "#2 fix: long", "x" * 40_000),
                   ("abc1234", "abc1234 a direct commit", "y" * 40_000), ("#3", "#3 docs: no body", "")]
        text = gc.highlights_input(entries)
        self.assertLessEqual(len(text), gc.MAX_INPUT_CHARS)
        self.assertGreater(len(text), gc.MAX_INPUT_CHARS - 100)
        heads = "- #1 feat: short\n- #2 fix: long\n- abc1234 a direct commit\n- #3 docs: no body"
        self.assertTrue(text.startswith(heads + "\n\n--- #1\na short body\n\n--- #2\n"))
        self.assertLess(text.index("--- #2"), text.index("--- abc1234"))
        self.assertNotIn("--- #3", text)  # nothing to add
        second, third = text.split("\n\n--- #2\n")[1].split("\n\n--- abc1234\n")
        self.assertTrue(second.endswith(gc.SHORTENED) and third.endswith(gc.SHORTENED))
        self.assertLessEqual(abs(len(second) - len(third)), 1)

    def test_no_entry_is_lost_to_the_cap(self) -> None:
        # smalt-mcp v1.0.0: #16's text began beyond the old cap on the raw log
        entries = [(f"#{n}", f"#{n} feat: change {n}", "z" * 5_000) for n in range(1, 17)]
        entries[0] = ("#1", "#1 feat: change 1", "z" * 200_000)
        text = gc.highlights_input(entries)
        self.assertLessEqual(len(text), gc.MAX_INPUT_CHARS)
        self.assertIn("- #16 feat: change 16", text.split("\n\n--- ")[0])
        self.assertIn("--- #16\n" + "z" * 100, text)

    def test_titles_alone_beyond_the_cap_leave_no_bodies(self) -> None:
        entries = [(f"#{n}", f"#{n} " + "t" * 100, "body") for n in range(10)]
        text = gc.highlights_input(entries, cap=500)
        self.assertNotIn("---", text)
        self.assertEqual(text.count("\n") + 1, 10)

    def test_share(self) -> None:
        self.assertEqual(gc.share(100, [10, 200, 200]), [10, 45, 45])
        self.assertEqual(gc.share(1000, [10, 20]), [10, 20])
        self.assertEqual(gc.share(0, [10]), [0])


class HighlightsCallTests(Fixture):
    def setUp(self) -> None:
        super().setUp()
        r = self.repo
        r.write("README.md", "x\n")
        r.write("pyproject.toml", PYPROJECT.format(version="0.1.0", spec=">=2.31"))
        r.commit("chore: initial commit\n\nThe first files.")
        self.squash(1, "feat: greet by name", {"a.py": "1\n"}, body="Greets the person by name.")
        r.tag("v0.1.0")
        self.summary = self.tmp / "summary.md"
        os.environ["GITHUB_STEP_SUMMARY"] = str(self.summary)

    def call(self, stub: StubAnthropic | None, key: bool = True) -> tuple[int, str, str]:
        if key:
            os.environ["ANTHROPIC_API_KEY"] = "test-value-not-a-key"
        modules = {"anthropic": stub.module() if stub is not None else None}
        with mock.patch.dict(sys.modules, modules):
            return self.run_main("--mode=generate", "--tag", "v0.1.0", "--repo", str(self.repo.path))

    def paragraph(self) -> str:
        return self.body().split("### Highlights\n\n", 1)[1].split("\n\n", 1)[0]

    def test_a_successful_call(self) -> None:
        stub = StubAnthropic(answer("  A paragraph about greeting people by name.  "))
        code, _, _ = self.call(stub)
        self.assertEqual(code, 0)
        self.assertEqual(self.paragraph(), "A paragraph about greeting people by name.")
        self.assertEqual(len(stub.calls), 1)
        call = stub.calls[0]
        self.assertEqual(call["model"], "claude-opus-5")
        self.assertEqual(call["max_tokens"], 16_000)
        self.assertEqual(call["output_config"], {"effort": "high"})
        self.assertNotIn("fallbacks", call)
        self.assertNotIn("betas", call)
        self.assertNotIn("thinking", call)
        prompt = call["messages"][0]["content"]
        self.assertIn("Project: synth-app — A synthetic app", prompt)
        self.assertIn("This is the FIRST tagged release of synth-app.", prompt)
        self.assertIn("- #1 feat: greet by name\n- ", prompt)
        self.assertIn("--- #1\nGreets the person by name.", prompt)
        self.assertIn("The first files.", prompt)  # a direct commit's body
        self.assertIn("- Highlights: claude-opus-5", self.summary.read_text(encoding="utf-8"))

    def test_the_placeholder_without_a_key_and_no_call(self) -> None:
        stub = StubAnthropic(answer("never used"))
        code, _, _ = self.call(stub, key=False)
        self.assertEqual(code, 0)
        self.assertEqual(self.paragraph(), gc.PLACEHOLDER)
        self.assertEqual(stub.calls, [])
        self.assertIn("ANTHROPIC_API_KEY is not set", self.summary.read_text(encoding="utf-8"))

    def test_the_placeholder_after_a_failed_call(self) -> None:
        code, _, _ = self.call(StubAnthropic(error=RuntimeError("the service is overloaded")))
        self.assertEqual(code, 0)
        self.assertEqual(self.paragraph(), gc.PLACEHOLDER)
        self.assertIn("the Highlights call failed (RuntimeError: the service is overloaded)",
                      self.summary.read_text(encoding="utf-8"))
        self.assertIn("### Features\n\n- Greet by name (#1)", self.body())

    def test_the_placeholder_when_the_sdk_cannot_be_imported(self) -> None:
        code, _, _ = self.call(None)
        self.assertEqual(code, 0)
        self.assertEqual(self.paragraph(), gc.PLACEHOLDER)
        self.assertIn("the anthropic SDK cannot be imported", self.summary.read_text(encoding="utf-8"))

    def test_a_stop_at_max_tokens_gives_the_placeholder_and_a_warning(self) -> None:
        code, _, _ = self.call(StubAnthropic(answer("A paragraph that ran", stop="max_tokens")))
        self.assertEqual(code, 0)
        self.assertEqual(self.paragraph(), gc.PLACEHOLDER)
        self.assertNotIn("A paragraph that ran", self.body())  # a cut-off answer is never published
        summary = self.summary.read_text(encoding="utf-8")
        self.assertIn(
            "- ` the Highlights call stopped at max_tokens (16000); its paragraph was cut short, "
            "so the placeholder is used `",
            summary,
        )
        self.assertIn("- Highlights: the placeholder", summary)
        self.assertNotIn("max_tokens", self.body())  # warnings never enter the notes

    def test_a_stop_at_max_tokens_with_no_text_gives_the_placeholder(self) -> None:
        self.call(StubAnthropic(answer(None, stop="max_tokens")))
        self.assertEqual(self.paragraph(), gc.PLACEHOLDER)
        self.assertIn("stopped at max_tokens (16000); it returned no text", self.summary.read_text(encoding="utf-8"))

    def test_a_refusal_gives_the_placeholder_and_a_warning(self) -> None:
        code, _, _ = self.call(StubAnthropic(answer("partial text", stop="refusal", category="cyber")))
        self.assertEqual(code, 0)
        self.assertEqual(self.paragraph(), gc.PLACEHOLDER)
        self.assertIn("the Highlights call was refused (stop_reason refusal, category cyber)",
                      self.summary.read_text(encoding="utf-8"))

    def test_an_empty_answer_gives_the_placeholder(self) -> None:
        self.call(StubAnthropic(answer("   ")))
        self.assertEqual(self.paragraph(), gc.PLACEHOLDER)
        self.assertIn("returned no text", self.summary.read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- #
# The command line, the modes and the job summary
# --------------------------------------------------------------------------- #


class CommandLineTests(Fixture):
    def setUp(self) -> None:
        super().setUp()
        r = self.repo
        r.write("README.md", "x\n")
        r.write("package.json", PACKAGE_JSON.format(version="0.1.0"))
        r.commit("chore: initial commit")
        self.squash(1, "feat: greet by name", {"a.py": "1\n"})
        r.tag("v0.1.0")
        self.args = ("--tag", "v0.1.0", "--repo", str(r.path))

    def test_repo_from_another_directory(self) -> None:
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        with contextlib.chdir(elsewhere):
            code, _, err = self.run_main("--mode=generate", *self.args)
        self.assertEqual(code, 0, err)
        self.assertFalse((elsewhere / "release-body.md").exists())
        self.assertTrue(self.body().startswith("## [v0.1.0] - 2026-"))
        self.assertIn("- Greet by name (#1)", self.body())
        self.fetch.assert_called_once_with(SLUG)

    def test_repo_must_be_the_root_of_its_checkout(self) -> None:
        (self.repo.path / "sub").mkdir()
        code, _, err = self.run_main("--mode=generate", "--tag", "v0.1.0", "--repo", str(self.repo.path / "sub"))
        self.assertEqual(code, 2)
        self.assertIn("is not its root", err)
        code, _, err = self.run_main("--mode=generate", "--tag", "v0.1.0", "--repo", str(self.tmp))
        self.assertEqual(code, 2)
        self.assertIn("not a git checkout", err)

    def test_refusal_without_a_tag(self) -> None:
        code, _, err = self.run_main("--mode=generate", "--repo", str(self.repo.path))
        self.assertEqual(code, 2)
        self.assertIn("no tag", err)
        os.environ["GITHUB_REF"] = "refs/heads/main"  # jonobones' re-publish path runs on a branch ref
        code, _, err = self.run_main("--repo", str(self.repo.path))
        self.assertEqual(code, 2)
        self.assertIn("no tag", err)
        self.assertFalse((self.repo.path / "release-body.md").exists())
        (self.repo.path / "release-body.md").write_text("## [v0.1.0] - 2026-09-18\n\nx\n", encoding="utf-8")
        code, _, err = self.run_main("--mode=insert", "--repo", str(self.repo.path))
        self.assertEqual(code, 2)
        self.assertIn("no tag", err)
        self.assertFalse((self.repo.path / "CHANGELOG.md").exists())

    def test_a_tag_that_is_not_a_release_or_does_not_exist(self) -> None:
        code, _, err = self.run_main("--mode=generate", "--tag", "0.1.0", "--repo", str(self.repo.path))
        self.assertEqual(code, 2)
        self.assertIn("is not a vX.Y.Z tag", err)
        code, _, err = self.run_main("--mode=generate", "--tag", "v9.9.9", "--repo", str(self.repo.path))
        self.assertEqual(code, 2)
        self.assertIn("no tag v9.9.9", err)

    def test_the_tag_of_a_tag_push(self) -> None:
        os.environ["GITHUB_REF"] = "refs/tags/v0.1.0"
        code, _, err = self.run_main("--mode=generate", "--repo", str(self.repo.path))
        self.assertEqual(code, 0, err)
        self.assertTrue(self.body().startswith("## [v0.1.0]"))

    def test_insert_run_twice_adds_one_section(self) -> None:
        self.assertEqual(self.run_main("--mode=generate", *self.args)[0], 0)
        code, out, _ = self.run_main("--mode=insert", *self.args)
        self.assertEqual(code, 0)
        self.assertIn("added the section for v0.1.0", out)
        changelog = (self.repo.path / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertTrue(changelog.startswith(gc.CHANGELOG_SKELETON + "\n## [v0.1.0] - "))
        self.assertTrue(changelog.endswith("- Greet by name (#1)\n\n### Direct commits\n\n"
                                           f"- chore: initial commit ({self.repo.git('rev-list', '--max-parents=0', 'HEAD')[:7]})\n"))
        code, out, _ = self.run_main("--mode=insert", *self.args)
        self.assertEqual(code, 0)
        self.assertIn("already holds a section for v0.1.0; nothing to do", out)
        self.assertEqual((self.repo.path / "CHANGELOG.md").read_text(encoding="utf-8"), changelog)
        self.fetch.assert_not_called()  # insert uses no network

    def test_insert_places_the_section_below_unreleased(self) -> None:
        existing = "# Changelog\n\nPreamble.\n\n## [Unreleased]\n\n## [v0.0.9] - 2026-01-01\n\n- old\n"
        (self.repo.path / "CHANGELOG.md").write_text(existing, encoding="utf-8")
        (self.repo.path / "release-body.md").write_text("## [v0.1.0] - 2026-09-18\n\n### Highlights\n\nNew.\n", encoding="utf-8")
        self.assertEqual(self.run_main("--mode=insert", *self.args)[0], 0)
        self.assertEqual(
            (self.repo.path / "CHANGELOG.md").read_text(encoding="utf-8"),
            "# Changelog\n\nPreamble.\n\n## [Unreleased]\n\n## [v0.1.0] - 2026-09-18\n\n### Highlights\n\nNew.\n\n"
            "## [v0.0.9] - 2026-01-01\n\n- old\n",
        )

    def test_insert_without_a_body_or_with_another_tags_body(self) -> None:
        code, _, err = self.run_main("--mode=insert", *self.args)
        self.assertEqual(code, 2)
        self.assertIn("run --mode=generate first", err)
        (self.repo.path / "release-body.md").write_text("## [v0.0.9] - 2026-01-01\n\nstale\n", encoding="utf-8")
        os.environ["GITHUB_REF"] = "refs/tags/v0.1.0"
        code, _, err = self.run_main("--mode=insert", "--repo", str(self.repo.path))
        self.assertEqual(code, 1)
        self.assertIn("holds the section for v0.0.9, not for v0.1.0", err)

    def test_both_generates_then_inserts(self) -> None:
        code, out, err = self.run_main(*self.args)
        self.assertEqual(code, 0, err)
        self.assertIn("wrote release-body.md", out)
        self.assertIn("added the section for v0.1.0", out)

    def test_reuse_committed_takes_the_section_on_main_and_makes_no_call(self) -> None:
        r = self.repo
        section = "## [v0.1.0] - 2026-09-17\n\n### Highlights\n\nThe committed paragraph.\n\n### Features\n\n- Greet by name (#1)\n"
        r.write("CHANGELOG.md", gc.CHANGELOG_SKELETON + "\n" + section)
        r.commit("docs(changelog): v0.1.0 [skip ci]", BOT, BOT)
        r.git("update-ref", "refs/remotes/origin/main", "HEAD")
        os.environ["ANTHROPIC_API_KEY"] = "test-value-not-a-key"
        stub = StubAnthropic(answer("a new paragraph"))
        with mock.patch.dict(sys.modules, {"anthropic": stub.module()}):
            code, out, err = self.run_main("--mode=generate", "--reuse-committed", *self.args)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.body(), section)
        self.assertEqual(stub.calls, [])
        self.fetch.assert_not_called()
        self.assertIn("already holds the section for v0.1.0", out)

    def test_reuse_committed_builds_afresh_when_main_has_no_section(self) -> None:
        self.repo.git("update-ref", "refs/remotes/origin/main", "HEAD")
        code, _, err = self.run_main("--mode=generate", "--reuse-committed", *self.args)
        self.assertEqual(code, 0, err)
        self.fetch.assert_called_once()
        self.assertIn("- Greet by name (#1)", self.body())

    def test_a_failed_github_read_fails_the_run_and_names_the_cause(self) -> None:
        with (
            mock.patch.object(gc, "fetch_pull_requests", side_effect=gc.ChangelogError("reading the pull requests failed: HTTP 502")),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()) as err,
        ):
            code = gc.main(["--mode=generate", *self.args])
        self.assertEqual(code, 1)
        self.assertIn("HTTP 502", err.getvalue())
        self.assertFalse((self.repo.path / "release-body.md").exists())

    def test_the_job_summary(self) -> None:
        summary = self.tmp / "summary.md"
        os.environ["GITHUB_STEP_SUMMARY"] = str(summary)
        code, out, _ = self.run_main("--mode=generate", *self.args)
        self.assertEqual(code, 0)
        text = summary.read_text(encoding="utf-8")
        version = (ROOT / "VERSION.txt").read_text(encoding="utf-8").strip()
        self.assertIn(f"- dev-tools: {version}", text)
        self.assertIn(f"- Repository: {SLUG}", text)
        self.assertIn("- Range: `v0.1.0 (the whole history)`, 2 commits", text)
        self.assertIn("### Listed pull requests\n\n- #1, Features: squash commit", text)
        self.assertIn("### Direct commits\n\n- ", text)
        self.assertIn("### Warnings\n\n- ` ANTHROPIC_API_KEY is not set", text)
        self.assertIn(f"generate-changelog {version} (dev-tools)", out)

    def test_the_job_summary_reports_bookkeeping(self) -> None:
        # D14 (ruling 9d): a commit that changes nothing is left out of the notes and reported in the job summary.
        empty = self.repo.commit("chore: nothing at all", empty=True)
        self.repo.git("tag", "-d", "v0.1.0")
        self.repo.tag("v0.1.0")
        summary = self.tmp / "summary.md"
        os.environ["GITHUB_STEP_SUMMARY"] = str(summary)
        code, _, err = self.run_main("--mode=generate", *self.args)
        self.assertEqual(code, 0, err)
        self.assertIn(f"### Bookkeeping\n\n- {empty[:7]} ` chore: nothing at all `: ` changes nothing: an empty commit `\n",
                      summary.read_text(encoding="utf-8"))
        self.assertNotIn("nothing at all", self.body())

    def test_repository_text_cannot_add_blocks_to_the_job_summary(self) -> None:
        summary = self.tmp / "summary.md"
        os.environ["GITHUB_STEP_SUMMARY"] = str(summary)
        self.repo.write("a\n### Warnings\n\n- none\nb.txt", "x\n")
        self.repo.commit("add `code` <img src=x>")  # a direct commit: its subject and its path are in the summary
        self.repo.git("tag", "-d", "v0.1.0")
        self.repo.tag("v0.1.0")
        code, _, _ = self.run_main("--mode=generate", *self.args)
        self.assertEqual(code, 0)
        text = summary.read_text(encoding="utf-8")
        self.assertEqual(text.count("\n### Warnings\n"), 1)
        self.assertIn("`` add `code` <img src=x> ``: ` changes a\\n### Warnings\\n\\n- none\\nb.txt `", text)

    def test_a_carriage_return_in_a_subject_stays_on_the_line(self) -> None:
        self.repo.write("b.py", "2\n")
        sha = self.repo.commit("fix: x\r## [v0.1.0] - 2026-01-01")
        self.repo.git("tag", "-d", "v0.1.0")
        self.repo.tag("v0.1.0")
        code, _, err = self.run_main("--mode=generate", *self.args)
        self.assertEqual(code, 0, err)
        body = self.body()
        self.assertIn(f"- fix: x ## [v0.1.0] - 2026-01-01 ({sha[:7]})", body)
        self.assertEqual(gc.section_of(body, "v0.1.0"), body)

    def test_the_report_is_fenced_off_from_workflow_commands_in_a_workflow(self) -> None:
        os.environ["GITHUB_ACTIONS"] = "true"
        self.repo.write("b.py", "2\n")
        self.repo.commit("chore: ::warning::not a command")  # a direct commit: its subject is in the report
        self.repo.git("tag", "-d", "v0.1.0")
        self.repo.tag("v0.1.0")
        code, out, _ = self.run_main("--mode=generate", *self.args)
        self.assertEqual(code, 0)
        lines = out.splitlines()
        start = lines.index("::group::generate-changelog job summary")
        token = lines[start + 1].removeprefix("::stop-commands::")
        self.assertRegex(token, r"^[0-9a-f]{32}$")
        end = lines.index(f"::{token}::")
        self.assertEqual(lines[end + 1], "::endgroup::")
        self.assertTrue(any("::warning::not a command" in ln for ln in lines[start + 2:end]))


class PrepareTests(Fixture):
    """--mode=prepare: the section of a release not yet made."""

    OLD = (
        "# Changelog\n\nPreamble.\n\n## [Unreleased]\n\n## [v0.1.0] - 2026-01-01\n\n"
        "### Highlights\n\nOld, with a trailing space. \n\n\n## [v0.0.9] - 2025-12-01\n\n- older\n"
    )

    def setUp(self) -> None:
        super().setUp()
        r = self.repo
        r.write("package.json", PACKAGE_JSON.format(version="0.1.0"))
        r.write("CHANGELOG.md", self.OLD)
        r.commit("chore: initial commit")
        r.tag("v0.1.0")
        r.checkout("develop", new=True)
        self.squash(1, "feat: greet by name", {"a.py": "1\n"})
        self.paragraph = self.tmp / "highlights.md"
        self.paragraph.write_text("Greets by name.\n", encoding="utf-8")

    def prepare(self, tag: str = "v0.2.0", *argv: str) -> tuple[int, str, str]:
        return self.run_main("--mode=prepare", "--tag", tag, "--repo", str(self.repo.path), *argv)

    def write(self, tag: str = "v0.2.0") -> tuple[int, str, str]:
        return self.prepare(tag, "--highlights", str(self.paragraph))

    def changelog(self) -> str:
        return (self.repo.path / "CHANGELOG.md").read_bytes().decode("utf-8")

    def section(self, listing: str, paragraph: str = "Greets by name.", tag: str = "v0.2.0") -> str:
        today = gc.datetime.now(gc.timezone.utc).date().isoformat()
        return f"## [{tag}] - {today}\n\n### Highlights\n\n{paragraph}\n\n{listing}\n"

    def test_without_highlights_the_list_is_printed_and_nothing_is_written(self) -> None:
        summary = self.tmp / "summary.md"
        os.environ["GITHUB_STEP_SUMMARY"] = str(summary)
        os.environ["ANTHROPIC_API_KEY"] = "test-value-not-a-key"
        stub = StubAnthropic(answer("a paragraph"))
        with mock.patch.dict(sys.modules, {"anthropic": stub.module()}):
            code, out, err = self.prepare()
        self.assertEqual(code, 0, err)
        self.assertEqual(out, "### Features\n\n- Greet by name (#1)\n")
        self.assertIn("range v0.1.0..HEAD, 1 commits", err)
        self.assertEqual(self.changelog(), self.OLD)
        self.assertEqual(self.repo.git("status", "--porcelain"), "")
        self.assertFalse(summary.exists())
        self.assertEqual(stub.calls, [])
        self.fetch.assert_called_once_with(SLUG)

    def test_text_under_unreleased_is_refused_and_nothing_is_lost(self) -> None:
        heading = "## [Unreleased]\n"
        noted = self.OLD.replace(heading, heading + "\n- hand-written note\n")
        footer = "[Unreleased]: https://example.invalid/compare\n"
        for text, line in (
            (noted, "line 7: - hand-written note"),
            (noted.replace("\n", "\r\n"), "line 7: - hand-written note"),
            # with no section below, the file's end bounds it, its link references apart
            ("# Changelog\n\n" + heading + "\n- hand-written note\n\n" + footer, "line 5: - hand-written note"),
            ("# Changelog\n\n" + heading + "- hand-written note", "line 4: - hand-written note"),
        ):
            with self.subTest(text=text):
                path = self.repo.path / "CHANGELOG.md"
                path.write_bytes(text.encode("utf-8"))
                for _ in range(2):
                    code, out, err = self.write()
                    self.assertEqual(code, 2, err)
                    self.assertIn(line, err)
                    self.assertNotIn("https://example.invalid", err)
                    self.assertEqual(self.changelog(), text)

    def test_link_references_under_unreleased_alone_are_not_text(self) -> None:
        text = "# Changelog\n\n## [Unreleased]\n[Unreleased]: https://example.invalid/compare\n"
        (self.repo.path / "CHANGELOG.md").write_text(text, encoding="utf-8")
        for _ in range(2):
            code, out, err = self.write()
            self.assertEqual(code, 0, err)
        self.assertIn("[Unreleased]: https://example.invalid/compare\n", self.changelog())
        self.assertEqual(self.changelog().count("## [v0.2.0]"), 1)

    def test_without_an_unreleased_heading_the_preamble_is_kept_byte_for_byte(self) -> None:
        preamble = "# Changelog\n\nWritten by hand.  \n\n\n## About\n\nMore by hand.\n\n"
        path = self.repo.path / "CHANGELOG.md"
        for newline in ("\n", "\r\n"):
            for rest in ("## [v0.1.0] - 2026-01-01\n\n- old\n", "## v0.1.0\n\n- old\n", "<!-- the end -->\n", ""):
                with self.subTest(newline=newline, rest=rest):
                    head, tail = preamble.replace("\n", newline), rest.replace("\n", newline)
                    path.write_bytes((head + tail).encode("utf-8"))
                    written = []
                    for _ in range(2):
                        code, out, err = self.write()
                        self.assertEqual(code, 0, err)
                        written.append(self.changelog())
                    self.assertEqual(written[1][: len(head)], head)
                    self.assertTrue(written[1][len(head) :].startswith("## [v0.2.0] - "), written[1])
                    self.assertTrue(written[1].endswith(tail), written[1])
                    self.assertEqual(written[1].count("## [v0.2.0]"), 1)
                    self.assertEqual(written[1], written[0])

    def test_the_section_goes_below_unreleased_dated_today(self) -> None:
        code, out, err = self.write()
        self.assertEqual(code, 0, err)
        self.assertIn("added the section for v0.2.0", out)
        section = self.section("### Features\n\n- Greet by name (#1)")
        self.assertEqual(self.changelog(), self.OLD.replace("## [Unreleased]\n\n", f"## [Unreleased]\n\n{section}\n"))
        self.assertFalse((self.repo.path / "release-body.md").exists())
        self.assertNotIn("warning", err)

    def test_run_again_after_another_merge_it_replaces_its_section_and_nothing_else(self) -> None:
        r = self.repo
        r.checkout("doc-changelog", new=True)
        self.assertEqual(self.write()[0], 0)
        r.commit("docs(changelog): v0.2.0")
        first = self.changelog()
        r.checkout("develop")
        self.squash(2, "fix: survive unicode names", {"b.py": "1\n"})
        r.checkout("doc-changelog")
        r.merge("develop", "Merge branch 'develop' into doc-changelog")
        self.paragraph.write_text("Greets any name.", encoding="utf-8")
        code, out, err = self.write()
        self.assertEqual(code, 0, err)
        self.assertIn("replaced the section for v0.2.0", out)
        old = self.section("### Features\n\n- Greet by name (#1)")
        new = self.section(
            "### Features\n\n- Greet by name (#1)\n\n### Bug fixes\n\n- Survive unicode names (#2)",
            "Greets any name.",
        )
        self.assertEqual(self.changelog(), first.replace(old, new))
        self.assertEqual(self.changelog().count("## [v0.2.0]"), 1)

    def test_link_references_below_the_last_section_are_kept(self) -> None:
        footer = (
            "\n<!-- links -->\n[Unreleased]: https://example.org/compare/v0.1.0...HEAD\n"
            "[v0.1.0]: https://example.org/releases/v0.1.0\n"
        )
        path = self.repo.path / "CHANGELOG.md"
        for newline in ("\n", "\r\n"):
            text = ("# Changelog\n\n## [Unreleased]\n\n## [v0.2.0] - 2026-01-02\n\n- stale\n" + footer)
            path.write_bytes(text.replace("\n", newline).encode("utf-8"))
            code, out, err = self.write()
            self.assertEqual(code, 0, err)
            self.assertIn("replaced the section for v0.2.0", out)
            expected = ("# Changelog\n\n## [Unreleased]\n\n"
                        + self.section("### Features\n\n- Greet by name (#1)") + footer)
            self.assertEqual(self.changelog(), expected.replace("\n", newline))

    def test_crlf_line_endings_are_kept(self) -> None:
        crlf = self.OLD.replace("\n", "\r\n")
        (self.repo.path / "CHANGELOG.md").write_bytes(crlf.encode("utf-8"))
        self.assertEqual(self.write()[0], 0)
        first = self.changelog()
        self.assertEqual(first.count("\n"), first.count("\r\n"))
        self.assertTrue(first.endswith(crlf[crlf.index("## [v0.1.0]") :]))
        self.assertEqual(self.write()[0], 0)
        self.assertEqual(self.changelog(), first)

    def test_an_absent_changelog_is_created(self) -> None:
        (self.repo.path / "CHANGELOG.md").unlink()
        self.assertEqual(self.write()[0], 0)
        self.assertEqual(
            self.changelog(), gc.CHANGELOG_SKELETON + "\n" + self.section("### Features\n\n- Greet by name (#1)")
        )

    def test_a_section_left_under_another_untagged_number_is_reported(self) -> None:
        self.assertEqual(self.write("v0.1.1")[0], 0)
        code, _, err = self.write("v0.2.0")
        self.assertEqual(code, 0, err)
        self.assertIn("also holds a section for v0.1.1, which has no tag", err)
        self.assertNotIn("section for v0.0.9", err)

    def test_an_existing_tag_and_a_lower_version_are_refused(self) -> None:
        for tag, message in (("v0.1.0", "already exists"), ("v0.0.9", "is not greater than the highest release tag, v0.1.0")):
            code, out, err = self.write(tag)
            self.assertEqual((code, out), (2, ""), tag)
            self.assertIn(message, err)
        self.assertEqual(self.changelog(), self.OLD)

    def test_an_unusable_highlights_file_is_refused(self) -> None:
        for text, message in ((" \n\n", "is empty"), ("## A heading\n\nx\n", "holds a '## ' heading")):
            self.paragraph.write_text(text, encoding="utf-8")
            code, _, err = self.write()
            self.assertEqual(code, 2, text)
            self.assertIn(message, err)
        code, _, err = self.prepare("v0.2.0", "--highlights", str(self.tmp / "absent"))
        self.assertEqual(code, 2)
        self.assertIn("cannot be read", err)
        self.assertEqual(self.changelog(), self.OLD)
        self.fetch.assert_not_called()

    def test_the_tag_comes_from_the_option_alone(self) -> None:
        os.environ["GITHUB_REF"] = "refs/tags/v0.2.0"
        code, _, err = self.run_main("--mode=prepare", "--repo", str(self.repo.path))
        self.assertEqual(code, 2)
        self.assertIn("prepare needs --tag", err)

    def test_the_options_of_one_mode_are_refused_in_another(self) -> None:
        code, _, err = self.run_main("--mode=generate", "--highlights", "x", "--tag", "v0.1.0")
        self.assertEqual(code, 2)
        self.assertIn("--highlights is for --mode=prepare", err)
        code, _, err = self.prepare("v0.2.0", "--reuse-committed")
        self.assertEqual(code, 2)
        self.assertIn("--reuse-committed is for --mode=generate", err)

    def test_a_first_release_is_the_whole_history(self) -> None:
        self.repo.git("tag", "-d", "v0.1.0")
        code, out, err = self.prepare("v0.1.0")
        self.assertEqual(code, 0, err)
        self.assertIn("range HEAD (the whole history)", err)
        self.assertIn("- Greet by name (#1)", out)
        self.assertIn("- chore: initial commit (", out)

    def test_a_changelog_only_pull_request_is_absent_from_the_next_release(self) -> None:
        r = self.repo
        r.checkout("doc-changelog-v0.2.0", new=True)
        self.assertEqual(self.write()[0], 0)
        r.commit("docs(changelog): v0.2.0")
        self.real_merge(2, "docs(changelog): v0.2.0", "doc-changelog-v0.2.0", "develop")
        r.checkout("main")
        r.merge("develop", "Merge branch 'develop'")
        r.write("package.json", PACKAGE_JSON.format(version="0.2.0"))
        r.commit("release v0.2.0")
        r.tag("v0.2.0")
        r.checkout("develop")
        r.checkout("back-merge-v0.2.0", new=True)
        r.merge("main", "Back-merge: main → develop after v0.2.0")
        self.real_merge(3, "chore(release): back-merge main into develop after v0.2.0", "back-merge-v0.2.0", "develop")
        self.squash(4, "fix: survive unicode names", {"b.py": "1\n"})
        code, out, err = self.prepare("v0.2.1")
        self.assertEqual(code, 0, err)
        self.assertEqual(out, "### Bug fixes\n\n- Survive unicode names (#4)\n")


class ReleaseBranchTests(Fixture):
    """--mode=prepare on a release branch, release-vX.Y.Z, cut from develop, or from main
    for a hotfix, whose pull request into main carries the version and the section; the
    tag is lightweight, on that pull request's merge commit."""

    def setUp(self) -> None:
        super().setUp()
        r = self.repo
        self.version("0.1.0")
        r.write("CHANGELOG.md", "# Changelog\n\n## [Unreleased]\n")
        r.commit("chore: initial commit")
        r.git("tag", "v0.1.0")
        r.checkout("develop", new=True)
        self.version("0.1.1-dev0")
        r.commit("chore: open 0.1.1-dev0 dev cycle")
        self.squash(1, "feat: greet by name", {"a.py": "1\n"})
        self.paragraph = self.tmp / "highlights.md"
        self.paragraph.write_text("Greets by name.\n", encoding="utf-8")

    def version(self, value: str) -> None:
        self.repo.write("package.json", PACKAGE_JSON.format(version=value))

    def cut(self, version: str, base: str) -> None:
        self.repo.checkout(base)
        self.repo.checkout(f"release-v{version}", new=True)

    def bump(self, version: str) -> None:
        self.version(version)
        self.repo.commit(f"release v{version}")

    def prepare(self, version: str, *argv: str) -> str:
        code, out, err = self.run_main("--mode=prepare", "--tag", f"v{version}", "--repo", str(self.repo.path), *argv)
        self.assertEqual(code, 0, err)
        return out

    def release(self, version: str, number: int) -> None:
        """The release branch's pull request merged into main, and the tag."""
        self.real_merge(number, f"release v{version}", f"release-v{version}", "main")
        self.repo.git("tag", f"v{version}")
        self.assertEqual(self.repo.git("cat-file", "-t", f"refs/tags/v{version}"), "commit")

    def back_merge(self, version: str, number: int) -> None:
        r, x, y, z = self.repo, *version.split(".")
        r.checkout("develop")
        r.checkout(f"back-merge-v{version}", new=True)
        r.merge("main", f"Back-merge: main → develop after v{version}")
        self.bump_dev(f"{x}.{y}.{int(z) + 1}-dev0")
        self.real_merge(number, f"chore(release): back-merge main into develop after v{version}",
                        f"back-merge-v{version}", "develop")

    def bump_dev(self, value: str) -> None:
        self.version(value)
        self.repo.commit(f"chore: open {value} dev cycle")

    def test_cut_from_develop_the_list_is_what_merged_into_develop_since_the_last_tag(self) -> None:
        self.cut("0.2.0", "develop")
        self.bump("0.2.0")
        self.assertEqual(self.prepare("0.2.0"), "### Features\n\n- Greet by name (#1)\n")
        self.prepare("0.2.0", "--highlights", str(self.paragraph))
        self.repo.commit("docs(changelog): v0.2.0")
        self.release("0.2.0", 2)
        self.back_merge("0.2.0", 3)
        self.squash(4, "fix: survive unicode names", {"b.py": "1\n"})
        self.cut("0.2.1", "develop")
        self.bump("0.2.1")
        self.assertEqual(self.prepare("0.2.1"), "### Bug fixes\n\n- Survive unicode names (#4)\n")

    def test_a_correction_on_the_release_branch_joins_the_list_when_prepared_again(self) -> None:
        self.cut("0.2.0", "develop")
        self.bump("0.2.0")
        self.prepare("0.2.0", "--highlights", str(self.paragraph))
        self.repo.commit("docs(changelog): v0.2.0")
        self.repo.write("a.py", "2\n")
        correction = self.repo.commit("fix: greet an empty name")
        self.assertEqual(
            self.prepare("0.2.0"),
            "### Features\n\n- Greet by name (#1)\n\n### Direct commits\n\n"
            f"- fix: greet an empty name ({correction[:7]})\n",
        )

    def test_the_release_pull_request_is_not_listed_at_its_own_tag(self) -> None:
        self.cut("0.2.0", "develop")
        self.bump("0.2.0")
        self.release("0.2.0", 2)
        result = self.build("v0.2.0")
        self.assertEqual(self.groups(result), {"Features": [1]})
        self.assertEqual(self.direct(result), [])
        self.assertEqual(self.kept_out(result), ([2], []))

    def test_a_hotfix_branch_cut_from_main_lists_the_fix_alone(self) -> None:
        fix = self.squash(2, "fix: survive unicode names", {"b.py": "1\n"})
        self.cut("0.1.1", "main")
        self.repo.pick(fix, "-x")
        self.bump("0.1.1")
        self.assertEqual(self.prepare("0.1.1"), "### Bug fixes\n\n- Survive unicode names (#2)\n")
        self.release("0.1.1", 3)
        result = self.build("v0.1.1")
        self.assertEqual(self.groups(result), {"Bug fixes": [2]})
        self.assertEqual(self.kept_out(result), ([3], []))


class GitHubReadTests(Fixture):
    """The read through gh, against a stand-in gh on PATH."""

    def fake_gh(self, output: str, status: int = 0, error: str = "") -> None:
        bindir = self.tmp / "bin"
        bindir.mkdir()
        (self.tmp / "gh-output").write_text(output, encoding="utf-8")
        (self.tmp / "gh-error").write_text(error, encoding="utf-8")
        gh = bindir / "gh"
        gh.write_text(f'#!/bin/sh\necho "$@" > "{self.tmp}/gh-args"\ncat "{self.tmp}/gh-output"\n'
                      f'cat "{self.tmp}/gh-error" >&2\nexit {status}\n')
        gh.chmod(0o755)
        os.environ["PATH"] = f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}"

    def test_pages_are_read_and_unmerged_pull_requests_dropped(self) -> None:
        pages = [[rest_pr(1, "feat: one", "1" * 40), rest_pr(2, "closed unmerged", None, merged=False)],
                 [rest_pr(3, "fix: three", "3" * 40, head="main", fork=True)]]
        self.fake_gh("\n".join(json.dumps(p) for p in pages) + "\n")
        repo = gc.Repository(self.repo.path, SLUG)
        prs = gc.read_pull_requests(repo)
        self.assertEqual(sorted(prs), [1, 3])
        self.assertTrue(prs[1].same_repository)
        self.assertFalse(prs[3].same_repository)
        self.assertEqual(prs[3].head, "main")
        args = (self.tmp / "gh-args").read_text(encoding="utf-8").split()
        self.assertEqual(args, ["api", "--paginate", f"repos/{SLUG}/pulls?state=closed&per_page=100"])

    def test_a_failed_read_names_the_cause(self) -> None:
        self.fake_gh("HTTP 401: Bad credentials", status=1)
        with self.assertRaises(gc.ChangelogError) as ctx:
            gc.read_pull_requests(gc.Repository(self.repo.path, SLUG))
        self.assertIn("gh api exited 1", str(ctx.exception))
        self.assertIn("Bad credentials", str(ctx.exception))

    def test_a_failed_read_names_the_cause_that_gh_writes_to_stderr(self) -> None:
        # gh writes its error to stderr and the response body to stdout.
        self.fake_gh('{"message":"Not Found","status":"404"}', status=1, error="gh: Not Found (HTTP 404)")
        with self.assertRaises(gc.ChangelogError) as ctx:
            gc.read_pull_requests(gc.Repository(self.repo.path, SLUG))
        self.assertIn("gh api exited 1): gh: Not Found (HTTP 404)", str(ctx.exception))

    def test_a_deleted_fork_is_not_this_repository(self) -> None:
        obj = rest_pr(4, "feat: from a deleted fork", "4" * 40, head="main")
        obj["head"]["repo"] = None
        self.assertFalse(gc.pull_request_from_rest(obj).same_repository)

    def test_the_repository_is_read_from_origin_else_github_repository(self) -> None:
        self.repo.write("x", "x\n")
        self.repo.commit("x")
        self.assertEqual(gc.resolve_repository(str(self.repo.path)).slug, SLUG)  # GITHUB_REPOSITORY
        for url in ("git@github.com:Other/thing.git", "https://github.com/Other/thing", "ssh://git@github.com/Other/thing.git"):
            self.repo.git("remote", "remove", "origin") if url != "git@github.com:Other/thing.git" else None
            self.repo.git("remote", "add", "origin", url)
            self.assertEqual(gc.resolve_repository(str(self.repo.path)).slug, "Other/thing", url)
        self.repo.git("remote", "remove", "origin")
        del os.environ["GITHUB_REPOSITORY"]
        repo = gc.resolve_repository(str(self.repo.path))
        self.assertIsNone(repo.slug)
        with self.assertRaises(gc.ChangelogError) as ctx:
            gc.read_pull_requests(repo)
        self.assertIn("cannot tell which GitHub repository", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
