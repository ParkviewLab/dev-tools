# SPDX-FileCopyrightText: 2026 Gary Frattarola <garyf@parkviewlab.ai>
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The unit tests of scripts/git-bump's argument check and its help.

-h and --help print the usage and change nothing, wherever they are run. Any other
argument must be a bump kind or an exact version in the form the source of truth
takes, as the handbook's releases.md sets them: PEP 440 in its canonical form for
pyproject.toml, semver 2.0.0 for package.json and VERSION.txt, and carry no dev
marker, which the release gate refuses. Anything else is refused before a file is
touched, as `git bump -h` was not on 2026-12-09, when it
wrote "-h" into VERSION.txt and committed "release v-h".
"""

from __future__ import annotations

import unittest
from pathlib import Path

from backmerge_support import Sandbox, package_json_text, pyproject_text

VERSION_FILES = {
    "pyproject": ("pyproject.toml", lambda v: pyproject_text("demo", v)),
    "package": ("package.json", lambda v: package_json_text("demo", v)),
    "version-txt": ("VERSION.txt", lambda v: v + "\n"),
}


class BumpCase(unittest.TestCase):

    def setUp(self):
        self.sb = Sandbox()
        self.addCleanup(self.sb.cleanup)

    def repo(self, kind: str, version: str = "0.1.5") -> Path:
        wt = self.sb.tmp / kind
        wt.mkdir()
        self.sb.git(wt, "init", "-q")
        name, text = VERSION_FILES[kind]
        (wt / name).write_text(text(version))
        self.sb.git(wt, "add", name)
        self.sb.git(wt, "commit", "-q", "-m", "init")
        return wt

    def bump(self, wt: Path, *args):
        return self.sb.script("git-bump", *args, cwd=wt)

    def snapshot(self, wt: Path):
        return {
            "head": self.sb.git(wt, "rev-parse", "HEAD"),
            "status": self.sb.git(wt, "status", "--porcelain"),
            "files": {p.name: p.read_bytes() for p in wt.iterdir() if p.is_file()},
        }

    def assert_refused(self, wt: Path, arg: str):
        before = self.snapshot(wt)
        r = self.bump(wt, arg)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(f"'{arg}' is neither a bump kind", r.stderr)
        self.assertIn("nothing was changed", r.stderr)
        self.assertIn("usage: git bump", r.stderr)
        self.assertEqual(self.snapshot(wt), before)

    def assert_bumped(self, wt: Path, arg: str, new: str):
        r = self.bump(wt, arg)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.sb.git(wt, "log", "-1", "--format=%s"), f"release v{new}")
        self.assertEqual(self.sb.git(wt, "status", "--porcelain"), "")
        name, text = VERSION_FILES[self.kind_of(wt)]
        self.assertEqual((wt / name).read_text(), text(new))

    @staticmethod
    def kind_of(wt: Path) -> str:
        return wt.name


class HelpTest(BumpCase):

    def test_help_prints_the_usage_and_changes_nothing(self):
        for kind in VERSION_FILES:
            wt = self.repo(kind)
            for flag in ("-h", "--help"):
                with self.subTest(kind=kind, flag=flag):
                    before = self.snapshot(wt)
                    r = self.bump(wt, flag)
                    self.assertEqual(r.returncode, 0, r.stderr)
                    self.assertTrue(r.stdout.startswith("usage: git bump"), r.stdout)
                    self.assertEqual(r.stderr, "")
                    self.assertEqual(self.snapshot(wt), before)

    def test_help_needs_no_source_of_truth_and_no_clean_tree(self):
        bare = self.sb.tmp / "none"
        bare.mkdir()
        self.sb.git(bare, "init", "-q")
        (bare / "untracked.txt").write_text("x\n")
        for flag in ("-h", "--help"):
            with self.subTest(flag=flag):
                r = self.bump(bare, flag)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn("usage: git bump", r.stdout)

    def test_help_beside_another_argument_still_only_prints_the_usage(self):
        wt = self.repo("version-txt")
        before = self.snapshot(wt)
        r = self.bump(wt, "0.2.0", "-h")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("usage: git bump", r.stdout)
        self.assertEqual(self.snapshot(wt), before)

    def test_no_argument_or_two_arguments_print_the_usage_as_an_error(self):
        wt = self.repo("version-txt")
        before = self.snapshot(wt)
        for args in ((), ("patch", "minor")):
            with self.subTest(args=args):
                r = self.bump(wt, *args)
                self.assertEqual(r.returncode, 1)
                self.assertTrue(r.stderr.startswith("usage: git bump"), r.stderr)
                self.assertEqual(self.snapshot(wt), before)


class ArgumentTest(BumpCase):

    def test_a_typo_or_an_unknown_option_is_refused_in_every_source_of_truth(self):
        for kind in VERSION_FILES:
            wt = self.repo(kind)
            for arg in ("minr", "Patch", "-x", "--version", "", "v1.2.3", "01.2.3", "1.2.3 "):
                with self.subTest(kind=kind, arg=arg):
                    self.assert_refused(wt, arg)

    def test_the_semver_files_refuse_the_pep_440_forms(self):
        for kind in ("package", "version-txt"):
            wt = self.repo(kind)
            for arg in ("1.2", "1.2.3.dev0", "1.2.3rc1", "1.2.3.post1", "1.2.3-01", "1.2.3+"):
                with self.subTest(kind=kind, arg=arg):
                    self.assert_refused(wt, arg)

    def test_pyproject_refuses_the_semver_and_non_canonical_forms(self):
        wt = self.repo("pyproject")
        for arg in ("1.2.3-dev0", "1.2.3-rc.1", "1.2.3+local", "1.2.3.DEV0", "1.2.3.dev", "1.2.3c1"):
            with self.subTest(arg=arg):
                self.assert_refused(wt, arg)

    def test_a_dev_marker_is_refused_in_every_source_of_truth(self):
        cases = {
            "pyproject": ("1.1.0.dev0", "1.1.0rc1.dev2"),
            "package": ("1.1.0-dev0", "1.1.0-dev", "1.1.0-dev.1"),
            "version-txt": ("1.1.0-dev", "1.1.0-dev0"),
        }
        for kind, versions in cases.items():
            wt = self.repo(kind)
            for arg in versions:
                with self.subTest(kind=kind, arg=arg):
                    before = self.snapshot(wt)
                    r = self.bump(wt, arg)
                    self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                    self.assertIn(f"'{arg}' carries a dev marker", r.stderr)
                    self.assertIn("nothing was changed", r.stderr)
                    self.assertEqual(self.snapshot(wt), before)

    def test_a_valid_exact_version_is_written_and_committed(self):
        cases = {
            "pyproject": ("0.1.7", "1.0.0rc1", "1.0.0.post1", "1.1.0b2", "2.0", "1!3.0.0"),
            "package": ("0.1.7", "1.0.0-rc.1", "1.1.0-alpha", "1.2.0+build.5"),
            "version-txt": ("0.1.7", "1.0.0-rc.1", "1.1.0-1", "1.2.0"),
        }
        for kind, versions in cases.items():
            wt = self.repo(kind)
            for new in versions:
                with self.subTest(kind=kind, version=new):
                    self.assert_bumped(wt, new, new)

    def test_the_bump_kinds_still_bump(self):
        for kind in VERSION_FILES:
            wt = self.repo(kind)
            with self.subTest(kind=kind):
                self.assert_bumped(wt, "patch", "0.1.6")
                self.assert_bumped(wt, "minor", "0.2.0")
                self.assert_bumped(wt, "major", "1.0.0")

    def test_the_check_comes_before_the_dirty_tree_check(self):
        wt = self.repo("version-txt")
        (wt / "VERSION.txt").write_text("0.1.6\n")
        r = self.bump(wt, "minr")
        self.assertEqual(r.returncode, 1)
        self.assertIn("'minr' is neither a bump kind", r.stderr)
        self.assertNotIn("dirty", r.stderr)
        self.assertEqual((wt / "VERSION.txt").read_text(), "0.1.6\n")


class ReleaseBranchTest(BumpCase):
    """A release is bumped on its branch, release-vX.Y.Z, cut from develop, or from main
    for a hotfix, where the last release's tag is a lightweight tag on main."""

    def released(self, kind: str) -> Path:
        """main with v0.1.5 released by a pull request's merge, tagged lightweight, and
        develop holding it through the back-merge, at its dev placeholder where it has one."""
        wt = self.repo(kind)
        g = lambda *a: self.sb.git(wt, *a)
        g("switch", "-q", "-c", "develop")
        g("switch", "-q", "main")
        g("commit", "-q", "--allow-empty", "-m", "Release v0.1.5 (#5)")
        g("tag", "v0.1.5")
        g("switch", "-q", "develop")
        g("merge", "-q", "--no-ff", "main", "-m", "Back-merge: main → develop after v0.1.5")
        dev = {"pyproject": "0.1.6.dev0", "package": "0.1.6-dev0"}.get(kind)
        if dev:
            name, text = VERSION_FILES[kind]
            (wt / name).write_text(text(dev))
            g("commit", "-q", "-am", f"chore: open {dev} dev cycle")
        g("commit", "-q", "--allow-empty", "-m", "feat: since v0.1.5 (#6)")
        return wt

    def test_a_release_branch_cut_from_develop_is_bumped_from_the_last_release(self):
        for kind in VERSION_FILES:
            with self.subTest(kind=kind):
                self.setUp()
                wt = self.released(kind)
                develop = self.sb.git(wt, "rev-parse", "develop")
                self.sb.git(wt, "switch", "-q", "-c", "release-v0.2.0", "develop")
                self.assert_bumped(wt, "minor", "0.2.0")
                self.assertEqual(self.sb.git(wt, "branch", "--show-current"), "release-v0.2.0")
                self.assertEqual(self.sb.git(wt, "rev-parse", "HEAD^"), develop)
                self.assertEqual(self.sb.git(wt, "tag", "--list"), "v0.1.5")

    def test_a_version_already_released_is_refused(self):
        # a branch cut before v0.1.6's back-merge does not reach its tag
        for kind in VERSION_FILES:
            with self.subTest(kind=kind):
                self.setUp()
                wt = self.released(kind)
                g = lambda *a: self.sb.git(wt, *a)
                g("switch", "-q", "main")
                g("commit", "-q", "--allow-empty", "-m", "Release v0.1.6 (#7)")
                g("tag", "v0.1.6")
                g("switch", "-q", "-c", "release-v0.2.0", "develop")
                before = self.snapshot(wt)
                for arg in ("patch", "0.1.6"):
                    r = self.bump(wt, arg)
                    self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                    self.assertIn("the tag v0.1.6 already exists", r.stderr)
                    self.assertEqual(self.snapshot(wt), before)

    def test_a_hotfix_branch_cut_from_main_is_bumped(self):
        for kind in VERSION_FILES:
            with self.subTest(kind=kind):
                self.setUp()
                wt = self.released(kind)
                self.sb.git(wt, "switch", "-q", "-c", "release-v0.1.6", "main")
                r = self.bump(wt, "patch")
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn("bumped 0.1.5 -> 0.1.6 and committed", r.stdout)
                self.assertIn("pull request into main", r.stdout)
                self.assertNotIn("--follow-tags", r.stdout)


if __name__ == "__main__":
    unittest.main()
