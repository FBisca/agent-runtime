"""A plan kept in a plans repository belongs to the code repository its `repos` map names: every command that names a
plan, with no `--repo`, resolves that repository the same way."""

import argparse
import json
import subprocess

import pytest
import yaml
from agent_orchestrator import plan as yaml_plan
from agent_orchestrator import workbench
from test_discovery import DiscoveryFixture
from test_plan import contract

pytestmark = pytest.mark.integration


class PlansRepositoryFixture(DiscoveryFixture):
    """The fixture's repository is the code repository; a second repository, `plans`, holds its plans under `app/`."""

    def setUp(self):
        super().setUp()
        self.plans = self.root / "plans"
        self.plans.mkdir()
        subprocess.run(["git", "init", "-q", str(self.plans)], check=True)
        self.code_config({"plans": {"dir": str(self.plans / "app")}})
        self.plans_config({"repos": {"app": "../repo"}})
        self.plan = self.folder_plan("app")
        self.state = str(self.root / "state")

    def code_config(self, data):
        self.write_config(self.repo, data)

    def plans_config(self, data):
        self.write_config(self.plans, data)

    @staticmethod
    def write_config(root, data):
        path = root / ".orchestrate" / "config.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump(data), encoding="utf-8")

    def folder_plan(self, folder):
        plan = self.plans / folder / "2026-01-01-demo" / "plan.yaml"
        plan.parent.mkdir(parents=True)
        plan.write_text(yaml.safe_dump(contract(), sort_keys=False), encoding="utf-8")
        return plan

    def check(self, plan=None, *extra):
        return self.run_cli(
            "plan", "check", str(plan or self.plan), "--state-dir", self.state, *extra
        )

    def refused(self, *needles, plan=None):
        code, out, err = self.check(plan)
        self.assertEqual(code, 2, out + err)
        for needle in needles:
            self.assertIn(needle, err)
        return err


class ResolvedRepositoryTests(PlansRepositoryFixture):
    @pytest.mark.spec("A plan's repository is resolved in one place")
    def test_a_plan_in_a_plans_repository_belongs_to_the_mapped_repository(self):
        self.assertEqual(yaml_plan.repository(self.plan), self.repo.resolve())
        code, _, err = self.check()
        self.assertEqual(code, 0, err)
        code, out, err = self.run_cli("status", str(self.plan), "--json", "--state-dir", self.state)
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["repo"], str(self.repo.resolve()))

    @pytest.mark.spec("A plan's repository is resolved in one place")
    def test_every_command_reads_the_mapped_repositorys_config(self):
        # A key only the code repository's config holds: a command that read the plans repository's would not see it.
        self.code_config({"plans": {"dir": str(self.plans / "app")}, "ci": {"colour": "red"}})
        plan = str(self.plan)
        for argv in (
            ("plan", "check", plan, "--state-dir", self.state),
            ("plan", "approve", plan, "--state-dir", self.state),
            ("status", plan, "--state-dir", self.state),
            ("run", plan, "--state-dir", self.state),
            ("complete", plan, "T1", "--note", "n", "--state-dir", self.state),
            ("reroute", plan, "--route", "small=claude/x", "--state-dir", self.state),
            ("playbook", "brief", plan, "--state-dir", self.state),
            ("launch", plan, "--state-dir", self.state),
            ("workbench", "plan", plan, "--state-dir", self.state),
        ):
            with self.subTest(argv=argv[:2]):
                code, out, err = self.run_cli(*argv)
                self.assertEqual(code, 2, out + err)
                self.assertIn("ci.colour", err)

    @pytest.mark.spec("A plan's repository is resolved in one place")
    def test_a_workbench_view_keys_the_plan_under_the_mapped_repository(self):
        args = argparse.Namespace(repo=None)
        self.assertEqual(workbench.repository_of(args, self.plan), self.repo.resolve())
        self.assertEqual(workbench.repository_of(args, self.plans / "app"), self.repo.resolve())

    @pytest.mark.spec("A plan's repository is resolved in one place")
    def test_a_plan_in_its_code_repository_belongs_to_that_repository(self):
        plan = self.repo / "docs" / "plans" / "2026-01-01-demo" / "plan.yaml"
        plan.parent.mkdir(parents=True)
        plan.write_text(yaml.safe_dump(contract(), sort_keys=False), encoding="utf-8")
        self.code_config({})
        self.assertEqual(yaml_plan.repository(plan), self.repo.resolve())
        code, out, err = self.run_cli("status", str(plan), "--json", "--state-dir", self.state)
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["repo"], str(self.repo.resolve()))

    @pytest.mark.spec("A plan's repository is resolved in one place")
    def test_repo_wins_and_no_map_is_read(self):
        self.plans_config({"repos": {"app": "../nowhere"}})
        self.assertEqual(yaml_plan.repository(self.plan, self.repo), self.repo.resolve())
        code, _, err = self.check(None, "--repo", str(self.repo))
        self.assertEqual(code, 0, err)


class RefusedRepositoryTests(PlansRepositoryFixture):
    @pytest.mark.spec("A plan's repository is resolved in one place")
    def test_a_folder_with_no_entry_is_refused_naming_the_entries_and_repo(self):
        self.plans_config({"repos": {"app": "../repo", "web": "../repo"}})
        other = self.folder_plan("other")
        self.refused("'other'", "app, web", "--repo", plan=other)

    @pytest.mark.spec("A plan's repository is resolved in one place")
    def test_a_mapped_path_that_does_not_exist_is_refused(self):
        self.plans_config({"repos": {"app": "../nowhere"}})
        self.refused("repos.app", str(self.root / "nowhere"), "does not exist", "--repo")

    @pytest.mark.spec("A plan's repository is resolved in one place")
    def test_a_mapped_path_outside_any_git_repository_is_refused(self):
        (self.root / "plain").mkdir()
        self.plans_config({"repos": {"app": "../plain"}})
        self.refused("repos.app", str(self.root / "plain"), "not inside a git repository")

    @pytest.mark.spec("A plan's repository is resolved in one place")
    def test_a_plan_outside_the_mapped_repositorys_plans_dir_is_refused(self):
        self.code_config({})
        self.refused(str(self.plan), "plans.dir", str(self.repo / "docs" / "plans"))

    @pytest.mark.spec("A plans repository's config declares its repositories")
    def test_a_plans_repository_config_beside_another_node_fails_the_command(self):
        self.plans_config({"repos": {"app": "../repo"}, "checks": {"fast": "true"}})
        self.refused("checks", "repos")
