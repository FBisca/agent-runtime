"""The rules an implementer's shell command is judged by: what is provably safe, refused, or left to someone.

The deletes run against real folders and symlinks, because where a path leads is the question; git's answer
about the checkout and its configuration is injected, and `test_permission_hook.py` proves the real one.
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

    def judge(self, command, cwd=None, branch=BRANCH, top=None, config=None, **place):
        where = rules.Place(
            **{
                "worktree": str(self.tree),
                "branch": BRANCH,
                "temporary": str(self.scratch),
                "cwd": str(cwd or self.tree),
                "remote": "origin",
                **place,
            }
        )
        ref = "refs/heads/" + branch if branch else "HEAD"
        return rules.judge(
            command,
            where,
            checkout=lambda _cwd: (str(top or self.tree), ref),
            config=lambda _cwd, key: (config or {}).get(key, []),
        )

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
            "rm ~/file",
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
                self.assertNotEqual(self.judge(command).kind, rules.ALLOW)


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


@pytest.mark.spec("A force push is allowed only with a lease to the ticket's own branch")
class PushTests(RulesCase):
    def test_a_leased_push_to_the_tickets_branch_alone_is_allowed(self):
        self.check(
            rules.ALLOW,
            [
                "git push --force-with-lease origin " + BRANCH,
                "git push origin %s --force-with-lease" % BRANCH,
                "git push -u -q --force-with-lease --force-if-includes origin HEAD:" + BRANCH,
                "git push --force-with-lease=%s origin HEAD:refs/heads/%s" % (BRANCH, BRANCH),
                "git push --force-with-lease=%s:0a1b2c3 origin %s" % (BRANCH, BRANCH),
            ],
        )
        self.check(
            rules.ALLOW, ["git push --force-with-lease upstream " + BRANCH], remote="upstream"
        )

    def test_a_push_that_forces_without_a_lease_is_refused_with_the_lease_named(self):
        for push in ("--force origin %s", "-f origin %s", "-uf origin HEAD:%s", "origin +%s"):
            # git lets a plain force, in either spelling, override a lease that stands beside it
            for command in ("git push " + push, "git push --force-with-lease " + push):
                command %= BRANCH
                with self.subTest(command=command):
                    found = self.judge(command)
                    self.assertEqual(found.kind, rules.REFUSE)
                    way_out = found.reason.split("`")[1]
                    self.assertIn("--force-with-lease", way_out)
                    self.assertEqual(self.judge(way_out).kind, rules.ALLOW)

    def test_a_force_push_with_any_other_destination_is_left_to_a_person(self):
        lease = "git push --force-with-lease "
        self.check(
            rules.PERSON,
            [
                "git push --force",
                lease + "origin",
                lease + "origin HEAD",  # names what to push, not where to
                lease + "origin main",
                lease + "origin %s:main" % BRANCH,
                "git push origin +main",
                lease + "fork " + BRANCH,
                lease + "https://example.com/r.git " + BRANCH,
                lease + "origin %s main" % BRANCH,
                lease + "--tags origin " + BRANCH,
                lease + "--follow-tags origin " + BRANCH,
                lease + "origin :" + BRANCH,
                "git push origin :" + BRANCH,
                "git push --del origin " + BRANCH,
                "git push --force --delete origin " + BRANCH,
                "git push -fd origin " + BRANCH,
                "git push --mirror origin",
                "git push --force-with-lease=main origin " + BRANCH,  # no lease on this branch
                lease + "--no-force-with-lease origin " + BRANCH,
                lease + "--repo=fork " + BRANCH,
                "git -C ../outside push --force-with-lease origin " + BRANCH,
                "git -c remote.origin.url=../outside push --force origin " + BRANCH,
            ],
        )
        push = lease + "origin " + BRANCH
        self.check(rules.PERSON, [push], top=self.outside)
        self.check(rules.PERSON, [push], remote=None)
        self.check(rules.PERSON, [lease + "origin HEAD"], branch=None)

    def test_configuration_that_moves_a_bare_branch_name_elsewhere_is_seen(self):
        """`push.default=upstream` sends a ticket's branch, which tracks main, to main."""
        for config in (
            {"push.default": ["upstream"]},
            {"push.default": ["tracking"]},
            {"push.default": ["simple", "upstream"]},
            {"remote.origin.push": ["refs/heads/*:refs/heads/x/*"]},
        ):
            with self.subTest(config=config):
                push = "git push --force-with-lease origin "
                self.check(rules.PERSON, [push + BRANCH], config=config)
                self.check(rules.ALLOW, [push + "HEAD:" + BRANCH], config=config)
        self.check(rules.ALLOW, [push + BRANCH], config={"push.default": ["upstream", "simple"]})

    def test_a_push_that_forces_nothing_is_the_leads_to_judge(self):
        self.check(rules.LEAD, ["git push origin " + BRANCH, "git push"])


@pytest.mark.spec("A joined command is allowed only when every step is safe")
class JoinedTests(RulesCase):
    def test_a_line_of_safe_steps_is_allowed_whole(self):
        push = "git push --force-with-lease origin " + BRANCH
        self.check(
            rules.ALLOW,
            [
                "git add -A && git commit -m 'a message' && " + push,
                "git status; git diff HEAD~1 | git log --oneline\ngit show HEAD:src/a.py",
                "rm -rf src && ls -la src || echo gone; pwd",
                "git reset --soft HEAD~1 && git commit -q -m 'one commit' && git status --short",
                "git commit -m 'the body;\nof && a message'",
            ],
        )

    def test_a_step_that_is_not_safe_is_named_and_asked_for_alone(self):
        (self.tree / "link").symlink_to(self.outside)
        for command, step in (
            (
                "git commit -m wip && uv run pytest -q && git reset --soft HEAD~1",
                "uv run pytest -q",
            ),
            ("ln -s ../outside src/new && rm -rf src/new/file", "ln -s ../outside src/new"),
            ("cd src && rm notes.txt", "cd src"),
            ("git config push.default upstream; git status", "git config push.default upstream"),
            ("git checkout main && git reset --soft HEAD~1", "git checkout main"),
            ("git status && rm link/file", "rm link/file"),
            ("git add -A && git push origin " + BRANCH, "git push origin " + BRANCH),
            ("git -C ../outside status && pwd", "git -C ../outside status"),
            ("./ls && pwd", "./ls"),
            # these write a file anywhere, and git takes the start of the option for the whole
            ("git diff --output=../outside/file && pwd", "git diff --output=../outside/file"),
            ("git log --outp ../outside/file && pwd", "git log --outp ../outside/file"),
        ):
            with self.subTest(command=command):
                found = self.judge(command)
                self.assertEqual(found.kind, rules.REFUSE)
                self.assertIn("`%s`" % step, found.reason)
                self.assertIn("each step as its own command", found.reason)

    def test_a_refused_step_in_a_line_keeps_its_own_way_out(self):
        found = self.judge("git status && git reset --hard")
        self.assertIn("`git reset --hard`", found.reason)
        self.assertIn("git restore <file>", found.reason)

    def test_a_command_the_rules_cannot_read_is_refused_naming_what(self):
        for command, what in (
            ("rm $HOME/x", "a variable"),
            ('rm "${HOME}/x"', "a variable"),
            ("rm $(cat list)", "a command substitution"),
            ("rm `cat list`", "a command substitution"),
            ('git commit -m "$(cat message)"', "a command substitution"),
            ("diff <(ls) list", "a process substitution"),
            ("rm *.txt", "a glob"),
            ("rm notes.tx?", "a glob"),
            ("rm [ab].txt", "a glob"),
            ("rm {a,b}.txt", "a brace"),
            ("uv run pytest > log", "a redirect"),
            ("uv run pytest 2>&1", "a redirect"),
            ("git commit -F - <<EOF\nrm x\nEOF", "a heredoc"),
            ("rm a\\ b", "a backslash"),
            ("rm 'open", "a quote"),
            ("rm a & rm b", "a background"),
            ("(rm a)", "a subshell"),
            ("rm ~/x", "a home folder"),
            ("rm a # why", "a comment"),
            ("rm a\u00a0b", "a character"),
            ("rm a &&", "an operator"),
            ("TOKEN=x rm a", "a variable set"),
            ("for f in a b; do rm $f; done", "a loop, a condition"),
            ("git status && if true; then rm a; fi", "a loop, a condition"),
            ("bash -lc 'rm -rf src'", "`bash`"),
            ("/bin/sh -c 'rm -rf src'", "`sh`"),
            ("sudo rm a", "`sudo`"),
            ("env rm a", "`env`"),
            ("timeout 5 rm a", "`timeout`"),
            ("xargs rm", "`xargs`"),
            ("eval 'rm a'", "`eval`"),
            ("find . -name x -exec rm a +", "`find`"),
            ("rtk bypass rm a", "`rtk bypass`"),
            ("git status && bash -c 'rm a'", "`bash`"),
        ):
            with self.subTest(command=command):
                found = self.judge(command)
                self.assertEqual(found.kind, rules.REFUSE)
                self.assertIn(what, found.reason)
                self.assertIn("plain paths", found.reason)

    def test_a_program_that_hides_no_command_is_the_leads_to_judge(self):
        self.check(rules.LEAD, ["bash scripts/build.sh", "find . -name x", "env", "psql -c 'x'"])


@pytest.mark.spec("The command that will run is the one judged")
class FilteredTests(RulesCase):
    def test_a_step_behind_the_output_filter_gets_the_commands_own_verdict(self):
        for command in (
            "rm notes.txt",
            "rm ../outside/file",
            "git reset --soft HEAD~1",
            "git reset --hard",
            "git push --force-with-lease origin " + BRANCH,
            "git push --force origin " + BRANCH,
            "git push --force origin main",
            "git stash drop",
        ):
            with self.subTest(command=command):
                self.assertEqual(self.judge("rtk " + command), self.judge(command))
        self.check(
            rules.ALLOW,
            ["rtk git add -A && rtk git commit -m 'a b' && git status && rtk ls -la"],
        )

    def test_the_filter_does_not_vouch_for_what_it_does_itself(self):
        self.check(rules.LEAD, ["rtk", "rtk gain", "rtk -v git reset", "/tmp/rtk rm notes.txt"])


if __name__ == "__main__":
    unittest.main()
