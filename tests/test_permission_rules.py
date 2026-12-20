"""The rules an implementer's shell command is judged by: what is provably safe, refused, or left to someone.

The deletes run against real folders and symlinks, because where a path leads is the question; git's answer
about the checkout is injected, and `test_permission_hook.py` proves the real one.
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "packages" / "agent-runtime" / "src"))
import pytest  # noqa: E402
from agent_runtime import permission_rules as rules  # noqa: E402

pytestmark = pytest.mark.integration

BRANCH = "feat/slug-t1"


class RulesCase(unittest.TestCase):
    """A ticket's worktree and a temporary folder beside a folder that belongs to neither."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.tree, self.scratch = self.root / "tree", self.root / "scratch"
        self.outside = self.root / "outside"
        for folder in (self.tree / "src", self.scratch / "run", self.outside):
            folder.mkdir(parents=True)
        (self.tree / ".git").write_text("gitdir: elsewhere\n")
        (self.tree / "away").symlink_to(self.outside)
        (self.scratch / "to-git").symlink_to(self.tree / ".git")

    def judge(self, command, cwd=None, branch=BRANCH, top=None, **place):
        where = rules.Place(
            **{
                "worktree": str(self.tree),
                "branch": BRANCH,
                "temporary": str(self.scratch),
                "cwd": str(cwd or self.tree),
                **place,
            }
        )
        ref = "refs/heads/" + branch if branch else "HEAD"
        return rules.judge(command, where, lambda _cwd: (str(top or self.tree), ref))

    def check(self, kind, commands, **how):
        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(self.judge(command, **how).kind, kind)


@pytest.mark.spec("A delete inside the ticket's own folders is allowed")
class DeleteTests(RulesCase):
    def test_a_delete_below_the_worktree_or_the_temporary_folder_is_allowed(self):
        self.check(
            rules.ALLOW,
            [
                "rm notes.txt",
                "rm -rf src build/out",
                "rm -f -- -odd",
                "rm '=ls'",
                "rm -r 'with space' \"and this\"",
                "rm -rf %s/src %s/run" % (self.tree, self.scratch),
                "rm src/../notes.txt",
                "rm r\u00e9sum\u00e9.txt re\u0301sume\u0301.txt \u5c65\u6b74\u66f8.txt",
                "rm away",  # the link itself: what it points at stays
            ],
        )
        self.check(rules.ALLOW, ["rm -rf run"], cwd=self.scratch)

    def test_a_delete_that_leads_outside_both_folders_is_left_to_a_person(self):
        self.check(
            rules.PERSON,
            [
                "rm %s/file" % self.outside,
                "rm ../outside/file",
                "rm src/../../outside/file",
                "rm away/file",
                "rm -rf away/",  # the slash follows the link
                "rm notes.txt ../outside/file",
                "rm --unknown ../outside/file",
                "rm ~/file",
                "rm -rf %s-sibling" % self.tree,
            ],
        )
        self.check(rules.PERSON, ["rm file"], cwd=self.outside)

    def test_a_folder_that_became_a_link_is_no_longer_the_tickets_own(self):
        swapped = self.root / "swapped"
        swapped.symlink_to(self.outside)
        self.check(rules.PERSON, ["rm %s/file" % swapped], temporary=str(swapped))

    def test_a_delete_of_a_folder_itself_or_inside_git_is_left_to_a_person(self):
        self.check(
            rules.PERSON,
            [
                "rm -rf .",
                "rm -rf %s" % self.tree,
                "rm -rf %s/" % self.tree,
                "rm -rf src/..",
                "rm -rf %s" % self.scratch,
                "rm -rf ..",
                "rm .git",
                "rm -rf src/.git/hooks",
                "rm %s/to-git/config" % self.scratch,
            ],
        )
        nested = self.tree / "tmp" / "session"
        nested.mkdir(parents=True)
        self.check(rules.PERSON, ["rm -rf tmp"], temporary=str(nested))

    def test_a_git_folder_reached_through_or_behind_a_link_is_still_git(self):
        nested = self.tree / "nested"
        (nested / "admin").mkdir(parents=True)
        (nested / ".git").symlink_to("admin")
        (self.tree / "door").symlink_to(nested / ".git")
        (self.tree / "src" / ".git").symlink_to("../nested")
        self.check(
            rules.PERSON,
            [
                "rm nested/.git/config",
                "rm -rf nested/.git/",
                "rm door/config",
                "rm nested/admin/config",
                "rm src/.git/config",
            ],
        )

    def test_another_spelling_of_git_is_still_git(self):
        if not os.path.exists(self.tree / ".GIT"):
            self.skipTest("this filesystem tells .git and .GIT apart")
        (self.tree / "admin").mkdir()
        (self.tree / "src" / ".git").symlink_to("../admin")
        self.check(rules.PERSON, ["rm .GIT", "rm src/.GIT/config"])
        nested = self.tree / "tmp" / "session"
        nested.mkdir(parents=True)
        self.check(rules.PERSON, ["rm -rf TMP"], temporary=str(nested))

    def test_a_delete_the_rules_cannot_read_whole_is_not_allowed(self):
        for command in (
            "rm",
            "rm *.txt",
            "rm $HOME/x",
            'rm "$(pwd)/x"',
            "rm {a,b}",
            "rm =ls",
            'rm ""=ls',  # zsh still expands it: an empty piece does not end the start of the word
            "rm ''=ls",
            "rm ''=ls..=ls",
            "rm ''.git1==ls",
            "rm b==+x",
            "rm '../%s''/x'" % self.tree.name,  # zsh can read the two quotes as one in the name
            "rm a\\ b",
            "rm a\u00a0b",
            "rm .git~x",  # zsh can read the tilde as a pattern that matches .git
            "rm --unknown notes.txt",
            "rm notes.txt --unknown",
            "rm notes.txt > log",
            "rm notes.txt && make",
            "rm notes.txt\nmake",
            "rm notes.txt & make",
            "HOME=/x rm notes.txt",
            "sudo rm notes.txt",
            "rm 'open",
        ):
            with self.subTest(command=command):
                self.assertIn(self.judge(command).kind, (rules.LEAD, rules.PERSON))


@pytest.mark.spec("A reset that keeps every file is allowed on the ticket's branch")
class ResetTests(RulesCase):
    def test_a_reset_that_keeps_every_file_is_allowed_on_the_tickets_branch(self):
        self.check(
            rules.ALLOW,
            [
                "git reset",
                "git reset -q --soft HEAD~1",
                "git reset --mixed origin/main",
                "git reset HEAD -- src/a.py",
            ],
        )

    def test_a_hard_reset_is_refused_with_the_safer_ways_named(self):
        for command in ("git reset --hard", "git reset -q --hard HEAD~1", "git reset --har"):
            with self.subTest(command=command):
                found = self.judge(command)
                self.assertEqual(found.kind, rules.REFUSE)
                self.assertIn("git reset --soft", found.reason)
                self.assertIn("git restore <file>", found.reason)

    def test_a_reset_of_another_branch_folder_or_configuration_is_not_allowed(self):
        self.check(rules.LEAD, ["git reset --soft HEAD~1"], branch="main")
        self.check(rules.LEAD, ["git reset --soft HEAD~1"], branch=None)
        self.check(rules.PERSON, ["git reset --soft HEAD~1"], top=self.outside)
        self.check(
            rules.PERSON,
            [
                "git -C ../outside reset --soft HEAD~1",
                "git --git-dir=../outside/.git reset",
                "git --work-tree ../outside reset",
                "git -c core.fsmonitor=./x reset",
            ],
        )

    def test_a_reset_that_can_change_files_is_not_allowed(self):
        self.check(
            rules.LEAD,
            ["git reset --merge", "git reset --keep HEAD~1", "git reset --recurse-submodules"],
        )


if __name__ == "__main__":
    unittest.main()
