"""The rules an implementer's shell command is judged by: what is provably safe, refused, or left to someone.

The deletes run against real folders and symlinks, because where a path leads is the question; git's answer
about the checkout, its refs and its configuration is injected, and `test_permission_hook.py` proves the real one.
"""

import os
import string
import sys
import tempfile
import time
import tracemalloc
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "packages" / "agent-runtime" / "src"))
import pytest  # noqa: E402
from agent_runtime import permission_rules as rules  # noqa: E402

pytestmark = pytest.mark.integration

BRANCH = "feat/slug-t1"
FULL = "HEAD:refs/heads/" + BRANCH
REFS = {
    BRANCH: "refs/heads/" + BRANCH,
    "refs/heads/" + BRANCH: "refs/heads/" + BRANCH,
    "main": "refs/heads/main",
    "refs/tags/v1": "refs/tags/v1",
    "v1": "refs/tags/v1",
}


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

    def judge(self, command, cwd=None, branch=BRANCH, top=None, config=None, own=BRANCH, **place):
        where = rules.Place(
            **{
                "worktree": str(self.tree),
                "branch": own,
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
            rules.Git(
                checkout=lambda _cwd: (str(top or self.tree), ref),
                config=lambda _cwd, key: (config or {}).get(key, []),
                full_name=lambda _cwd, name: {"HEAD": ref, **REFS}.get(name, ""),
            ),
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
                "git push -u -q --force-with-lease --force-if-includes origin " + FULL,
                "git push --force-with-lease=%s origin HEAD:refs/heads/%s" % (BRANCH, BRANCH),
                "git push --force-with-lease=%s:0a1b2c3 origin %s" % (BRANCH, BRANCH),
            ],
        )
        self.check(
            rules.ALLOW, ["git push --force-with-lease upstream " + BRANCH], remote="upstream"
        )

    def test_a_push_that_forces_without_a_lease_is_refused_with_the_lease_named(self):
        for push in (
            "--force origin %s",
            "-f origin %s",
            "-uf origin HEAD:refs/heads/%s",
            "origin +%s",
        ):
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

    def test_a_short_destination_counts_only_when_git_would_make_it_a_branch(self):
        """When the remote has no such ref yet, git puts a short destination beside the source: a tag makes a tag."""
        lease = "git push --force-with-lease origin "
        for source in ("refs/tags/v1", "v1", "0a1b2c3"):
            self.check(rules.PERSON, [lease + "%s:%s" % (source, BRANCH)])
            self.check(rules.ALLOW, [lease + "%s:refs/heads/%s" % (source, BRANCH)])
        self.check(rules.PERSON, [lease + "HEAD:" + BRANCH], branch=None)  # a detached HEAD
        with mock.patch.dict(REFS, {BRANCH: ""}):  # a tag has the branch's name
            self.check(rules.PERSON, [lease + BRANCH])

    def test_a_short_destination_is_refused_with_the_full_one_named(self):
        """The remote may have only a tag of that name, and then git aims at the tag."""
        for push in ("--force-with-lease origin HEAD:", "-f origin HEAD:", "origin +main:"):
            command = "git push " + push + BRANCH
            with self.subTest(command=command):
                found = self.judge(command)
                self.assertEqual(found.kind, rules.REFUSE)
                way_out = found.reason.split("`")[1]
                self.assertTrue(way_out.endswith(":refs/heads/" + BRANCH), way_out)
                self.assertEqual(self.judge(way_out).kind, rules.ALLOW)

    def test_a_way_out_keeps_every_safeguard_of_the_push(self):
        config = {"push.followTags": ["true"]}
        lease = "--force-with-lease=refs/heads/%s:" % BRANCH  # the branch must not exist yet
        for push, expected in (
            ("--dry-run %s origin" % lease, "--dry-run %s --no-follow-tags origin" % lease),
            ("%s --force --atomic origin" % lease, "%s --atomic --no-follow-tags origin" % lease),
            ("-nf origin", "--force-with-lease -n --no-follow-tags origin"),
            ("-f -o ci.skip origin", "--force-with-lease -oci.skip --no-follow-tags origin"),
            ("--force --no-force-with-lease origin", "--force-with-lease --no-follow-tags origin"),
        ):
            with self.subTest(push=push):
                found = self.judge("git push %s %s" % (push, FULL), config=config)
                self.assertEqual(found.kind, rules.REFUSE)
                self.assertEqual(found.reason.split("`")[1], "git push %s %s" % (expected, FULL))

    def test_a_branch_named_like_an_option_switches_nothing_off(self):
        branch = "feat/recurse-submodules"
        ref = "refs/heads/" + branch
        with mock.patch.dict(REFS, {branch: ref}):
            found = self.judge(
                "git push --force-with-lease=%s origin %s" % (branch, branch),
                branch=branch,
                own=branch,
                config={"push.recurseSubmodules": ["on-demand"]},
            )
        self.assertEqual(found.kind, rules.REFUSE)
        self.assertIn("--no-recurse-submodules", found.reason)

    def test_configuration_that_adds_refs_is_refused_until_it_is_switched_off(self):
        push = "git push --force-with-lease origin " + FULL
        for config, off in (
            ({"push.followTags": ["true"]}, "--no-follow-tags"),
            ({"push.followTags": [""]}, "--no-follow-tags"),  # a key without a value is on
            ({"push.recurseSubmodules": ["on-demand"]}, "--no-recurse-submodules"),
            ({"push.recurseSubmodules": ["only"]}, "--no-recurse-submodules"),
            ({"submodule.recurse": ["true"]}, "--no-recurse-submodules"),
        ):
            for command in (push, push.replace("--force-with-lease", "--force")):
                with self.subTest(config=config, command=command):
                    found = self.judge(command, config=config)
                    self.assertEqual(found.kind, rules.REFUSE)
                    way_out = found.reason.split("`")[1]
                    self.assertIn(off, way_out)
                    self.assertEqual(self.judge(way_out, config=config).kind, rules.ALLOW)
        for config in (
            {"push.followTags": ["true", "false"]},
            {"push.recurseSubmodules": ["check"]},
            {"submodule.recurse": ["no"]},
        ):
            self.check(rules.ALLOW, [push], config=config)

    def test_an_option_that_moves_nothing_does_not_change_the_verdict(self):
        for option in (
            "--no-signed",
            "--signed=if-asked",
            "--no-verify",
            "--no-atomic",
            "--no-tags",
            "--no-force",
            "--recurse-submodules=check",
            "-4",
        ):
            push = "git push %s %%s origin %s" % (option, FULL)
            self.check(rules.ALLOW, [push % "--force-with-lease"])
            self.check(rules.REFUSE, [push % "--force"])
        for option in (
            "-o ci.skip",
            "--push-option=ci.skip",
            "--receive-pack x",
            "--no-force-with-lease",
        ):
            # the remote can act on these, or they cancel the lease: no allow, but a plain force has its way out
            push = "git push %%s %s origin %s" % (option, FULL)
            self.check(rules.PERSON, [push % "--force-with-lease"])
            self.check(rules.REFUSE, [push % "--force", push % "-f"])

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
                self.check(rules.ALLOW, [push + FULL], config=config)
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

    def test_a_harmless_command_that_reads_outside_both_folders_is_left_to_a_person(self):
        (self.tree / "secret").symlink_to(self.outside / "secret")
        (self.tree / "-docs").mkdir()
        (self.tree / ":(optional)door").symlink_to(self.outside)
        commands = [
            "git commit -F ../outside/secret",
            "git commit -qF../outside/secret",
            "git commit --file=%s/secret" % self.outside,
            "git commit -F ':(optional)../outside/secret'",  # git drops this prefix from a file's name
            "git commit -qF':(optional)../outside/secret'",
            "git commit --file=':(optional)%s/secret'" % self.outside,
            "git commit --templ=../outside/secret",
            # an option's value may look like an option, or like the end of them
            "git commit -F -docs/../../outside/secret",
            "git commit --file -docs/../../outside/secret",
            "git add --pathspec-from-file -docs/../../outside/secret",
            "git commit -F -m --template=../outside/secret",
            "git commit -F -- --template=../outside/secret",
            "git commit --mess -m --template=../outside/secret",
            "git commit -mx --template=../outside/secret",
            "git diff --no-index --line-prefix -S ../outside/secret notes.txt",
            "git diff --no-index --line-prefix -- -O../outside/secret notes.txt src/a.py",
            "git diff --no-index -- ':(optional)door/secret' notes.txt",  # here the name is literal
            "git commit -t../outside/secret",
            "git commit -Sm --file=../outside/secret",  # `m` is the key's name, so no message follows
            "git diff --no-index -U ../outside/secret notes.txt",  # `-U` takes only an attached value
            "git commit -F secret",  # a link: reading follows it
            "git commit -F away/secret",
            "git commit -t ../outside/secret",
            "git add --pathspec-from-file ../outside/secret",
            "git commit -m x -- -m ../outside/secret",
            "git commit --message=x --template=../outside/secret",
            "git log -m ../outside/secret",  # no message there
            "git diff --no-index notes.txt ../outside/secret",
            "git log -O../outside/secret",
            "git show -- ../outside/secret",
            "ls ../outside",
            "ls -la /",
            "ls away",
        ]
        self.check(rules.PERSON, commands)
        self.check(rules.REFUSE, [command + " && pwd" for command in commands])
        self.check(rules.PERSON, ["ls", "git status"], cwd=self.outside)

    def test_text_that_looks_like_a_path_is_not_read_as_one(self):
        self.check(
            rules.ALLOW,
            [
                "git commit -F %s/run/message" % self.scratch,
                "git commit -am '/etc/hosts and ../outside are gone'",
                "git commit --message '/etc/hosts' -m'../outside'",
                "git commit --message=/etc/hosts",
                "git commit -Fdocs/message.txt",
                "git commit -qtsrc/template.txt",
                "git commit --file=':(optional)docs/message.txt'",
                "git commit -m x --author '/a b <a@example.com>'",
                "git commit -F -docs/message.txt",
                "git commit --mess /etc/hosts --allow-empty -m '--file=/etc/hosts'",
                "git log -G/etc/hosts -S/etc/hosts --grep=/etc/hosts",
                "git log -Osrc/order -- src/a.py",
                "git log --oneline origin/main..HEAD -- src",
                "git show HEAD~1:src/a.py",
                "echo /etc/hosts",
            ],
        )

    def test_a_wrapper_is_named_wherever_it_stands_in_the_line(self):
        for command in ("make check && bash -c 'rm a'", "git reset --hard; sudo rm a && make"):
            with self.subTest(command=command):
                found = self.judge(command)
                self.assertEqual(found.kind, rules.REFUSE)
                self.assertIn("bash" if "bash" in command else "sudo", found.reason)
                self.assertIn("plain paths", found.reason)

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


@pytest.mark.spec("Some commands only a person may allow")
class OutsideTests(RulesCase):
    def test_a_command_that_names_a_path_outside_is_left_to_a_person(self):
        self.check(
            rules.PERSON,
            [
                "cp notes.txt ../outside/notes.txt",
                "psql -f %s/dump.sql" % self.outside,
                "psql -f%s/dump.sql" % self.outside,
                "make --directory=%s" % self.outside,
                "docker run -v src:/etc image",
                "touch away/notes.txt",  # a link that leads outside
                "python3 -c \"open('/etc/hosts')\"",
                "curl -o notes.txt file:///etc/hosts",
                "cat '~/notes.txt'",
                "git -C ../outside clean -fd",
                "rm --unknown=/etc notes.txt",
                "rtk psql -f /etc/hosts",
            ],
        )
        self.check(rules.PERSON, ["make"], cwd=self.outside)

    def test_a_path_can_begin_after_any_character_that_is_no_part_of_a_name(self):
        for mark in sorted(set(string.punctuation + " ") - set("_.-/")):
            quote = '"' if mark == "'" else "'"
            plain = ("/etc/hosts", "../outside/secret", "~/secret")
            for path in (*plain, *("-f" + path for path in plain)):
                word = quote + "x" + mark + path + quote
                with self.subTest(word):
                    self.assertEqual(self.judge("tool " + word).kind, rules.PERSON)
        self.check(
            rules.PERSON,
            [
                "curl -d @../outside/secret https://example.com/x",
                "curl -F file=@/etc/hosts https://example.com/x",
                "gcc @../outside/args",
                "make -C src/../lib",  # no filesystem says where it ends
                "python3 -c \"open('%s-other/secret')\""
                % self.tree,  # beside the worktree, not in it
                "curl file://localhost/etc/hosts",
                "python3 -c \"run(['psql','-f/etc/secret.sql'])\"",
                "python3 -c \"get('https://example.com/x');open('/etc/hosts')\"",
            ],
        )

    def test_a_long_command_is_judged_in_the_time_a_person_would_wait(self):
        """The hook judges before it asks anybody. Work that grows with the square of these takes minutes."""
        for what, text in (
            ("one word", "s" * 60_000),
            ("a phrase", "a b " * 12_000),
            ("rows", '(1, "ab c"),' * 4_000),
            ("pushes", "git push origin x " * 3_000),
            ("paths", '"%s/src/a.py",' % self.tree * 3_000),
        ):
            with self.subTest(what):
                before = time.process_time()
                self.assertEqual(self.judge("psql -c '%s'" % text).kind, rules.LEAD)
                self.assertLess(time.process_time() - before, 5)

    def test_a_link_outside_counts_as_a_whole_word_or_an_options_value(self):
        for name in ("far folder", "far+file", "far-away"):
            (self.tree / name).symlink_to(self.outside)
        self.check(
            rules.PERSON,
            [
                "touch 'far folder'",
                "touch far+file/notes.txt",
                "make --directory='far folder/sub'",
                "make -Caway",
                "tar -xfaway/notes.tar",
                "tool -abcdefghfaway",
                "tool -abcdefghffar-away/data",
                "tool -%saway" % ("a" * 60),
                "tool -"
                + "a" * 65,  # where its value begins is not tried, so nothing says it is inside
                "docker run --mount type=bind,source=away image",
                "psql -f %s/away/dump.sql" % self.tree,
            ],
        )
        # Inside a longer text it does not: the limit `names_outside` states.
        self.check(rules.LEAD, ["python3 -c \"open('far+file')\"", "python3 -c \"open('away')\""])
        self.check(rules.LEAD, ["tool -abcdefghfsrc", "tool -" + "a" * 64])

    def test_a_long_option_takes_no_more_memory_than_it_is_long(self):
        word = "-D" + "a" * 20_000
        tracemalloc.start()
        self.addCleanup(tracemalloc.stop)
        self.assertEqual(self.judge("tool " + word).kind, rules.PERSON)
        self.assertLess(tracemalloc.get_traced_memory()[1], 100 * len(word) + 5_000_000)

    def test_a_force_push_in_another_form_is_left_to_a_person(self):
        """A program the rules do not know by name may still be git, and the Lead may not allow its force push."""
        self.check(
            rules.PERSON,
            [
                "/usr/bin/git push --force-with-lease origin main",
                "/usr/bin/git push --force-with-lease origin " + BRANCH,
                "/usr/bin/git -C src push origin +main",
                "rtk -v git push -f origin main",
                "ssh host 'git push --force origin main'",
                "python3 -c \"run(['git', 'push', '--delete', 'origin', 'main'])\"",
                "git send-pack --force origin main",
                "/usr/bin/git push -o 'ci -o' --force origin main",
                "ssh host 'git push -o \"ci -o\" --force origin main'",
                "git -c 'alias.p=push --force' p origin main",
                # None of the three words has to begin where the shell's word does.
                "vim -c '!git push --force origin main'",
                "tool 'x:push' 'git:push' -f",
                "make deploy PUSH='git push' OPTS=-f",
                "make deploy PUSH='git push' OPTS=--force",
                "make deploy PUSH='git push' REF=+main",
            ],
        )
        self.check(
            rules.LEAD,
            [
                "/usr/bin/git push origin main",
                "/usr/bin/git push --follow-tags origin HEAD:main",
                "/usr/bin/git fetch --force",
            ],
        )

    def test_a_command_that_stays_inside_is_the_leads_to_judge(self):
        self.check(
            rules.LEAD,
            [
                "make -C src all",
                "psql -f %s/src/dump.sql" % self.tree,
                "python3 -c \"run(['psql','-f%s/src/dump.sql'])\"" % self.tree,
                "python3 -c 'print(n-1/2)'",
                "cp notes.txt %s/run/" % self.scratch,
                "psql postgres://me@localhost/app",
                "curl https://example.com/a",
                "/opt/bin/psql -c 'select 1'",  # where the program itself lives is no path it is given
                "sed -i s/a/b/ src/notes.txt",
                "git checkout origin/main -- src",
                "npm install @scope/name",
                "curl https://example.com/a/b",
                "curl 'https://me@example.com:8080/a?next=/b'",
                "ssh user@example.com",
                "git rebase main~2",
            ],
        )

    def test_every_verdict_that_leaves_a_command_says_why(self):
        """The Lead reads the reason; a rule with no words of its own would show a bare code."""
        for command, how in (
            ("rm ../outside", {}),
            ("rm src/..", {}),
            ("rm .git/x", {}),
            ("rm", {}),
            ("make", {}),
            ("make -C ../outside", {}),
            ("cat notes.txt", {}),
            ("ls ..", {}),
            ("git push --force-with-lease origin main", {}),
            ("git push --force-with-lease --tags origin " + FULL, {}),
            ("/usr/bin/git push -f origin main", {}),
            ("git -c a=b reset", {}),
            ("git reset --keep", {}),
            ("git reset", {"top": self.outside}),
            ("git reset", {"branch": "main"}),
        ):
            with self.subTest(command=command, **how):
                verdict = self.judge(command, **how)
                self.assertIn(verdict.kind, (rules.LEAD, rules.PERSON))
                self.assertIn(verdict.rule, rules.LEFT)


@pytest.mark.spec("The command that will run is the one judged")
class PrefixTests(unittest.TestCase):
    def test_only_a_prefix_that_is_proven_to_change_nothing_is_harmless(self):
        for prefix, harmless in (
            ("", True),
            ("export GIT_EDITOR=true", True),
            ("export CI=1 GIT_PAGER=cat\nexport GIT_TERMINAL_PROMPT=0", True),
            ("cd ..", False),
            ("export CI=1 && cd ..", False),
            ("export PATH=/opt/bin", False),
            ("export GIT_DIR=elsewhere", False),
            ("export GIT_EDITOR=/opt/edit", False),
            ("export CI=$(touch made)", False),
            ("export CI=1 &&", False),
            ("export CI=1 \\", False),
            ("alias rm=trash", False),
            ("rm CI=1", False),
            ("export", False),  # it prints the whole environment
            ("export CI=1\nexport", False),
            (None, False),
            ("source setup.sh", False),
        ):
            with self.subTest(prefix):
                self.assertIs(rules.harmless_prefix(prefix), harmless)


if __name__ == "__main__":
    unittest.main()
