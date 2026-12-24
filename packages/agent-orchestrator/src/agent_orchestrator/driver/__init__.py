"""Small orchestration records and the `run` dispatch driver.

No model calls and no shell evaluation. Only `run` starts workers, and only through `agent-runtime call`.

The package is a facade: every engine collaborator lives in the module beside it - the state and its
locks in `state.py`, the round in `lifecycle.py`, a worker's report and the Lead's answer in
`answers.py` and `findings.py`, the routing in `routing.py`, the plan's acceptance in `acceptance.py`, the Lead's attention in `attention.py`, the handlers in
`commands.py` - and the names below are re-exported so a caller, a test and the entry points keep
asking `driver.<name>`.
"""

__all__ = [
    "PUBLISHED_PREFIX",
    "PUSH_RULES",
    "ci_words",
    "Unreachable",
    "PUBLISHED_REFS",
    "commit_words",
    "open_words",
    "publish",
    "published_contract",
    "publishes",
    "refresh_branch",
    "ACCEPTED_STATES",
    "ARCHIVE",
    "ARCHIVE_MENU",
    "ARCHIVE_REBUILDS",
    "ATTEMPT_LETTERS",
    "Acceptance",
    "ATTENTION",
    "BRIEF",
    "MESSAGE_TEXT_LIMIT",
    "SETUP_TIMEOUT",
    "plan_note",
    "Answers",
    "Any",
    "Archive",
    "ArchiveSurface",
    "Attention",
    "BACKENDS",
    "BUILDERS",
    "Book",
    "BookSurface",
    "Briefs",
    "CHECKS_WARNING",
    "CHECK_INSTRUCTIONS",
    "CI_EXCERPT_CHARS",
    "CI_STEP_LINES",
    "CONTRACT",
    "CONTEXT_LEVELS",
    "FENCE",
    "DECISION_KEYS",
    "DRIVER_ID",
    "DRIVER_MARKS",
    "Dispatch",
    "Driver",
    "FAILURE_LINE",
    "Findings",
    "Gates",
    "IntentUnsettled",
    "JsonRefusal",
    "Lifecycle",
    "MACHINE_LEVELS",
    "MACHINE_STEP",
    "MATRIX",
    "OPEN",
    "PACKET_TEXT",
    "PARKED",
    "PARK_ASK_EVERY",
    "PARK_ASK_FIRST",
    "PAYLOAD_WARNINGS",
    "Path",
    "PlanError",
    "Pull",
    "PullSurface",
    "REQUEST_FACTS_FROM",
    "REVIEW_FACTS_FROM",
    "ROUTE",
    "Refused",
    "Routes",
    "SILENT",
    "STATEMENTS",
    "STEPS",
    "SpawnSurface",
    "Spawning",
    "TDD_SKILL_ENV",
    "TDD_SKILL_PLACES",
    "TREE_TIMEOUT",
    "TURN_ENDED",
    "USAGE_COLUMNS",
    "Unreadable",
    "VERDICTS",
    "WAITING",
    "YAML_ARCHIVE_ACCEPTANCE",
    "acceptance_context",
    "add_await_command",
    "add_complete_command",
    "add_context_command",
    "add_decide_command",
    "add_evidence_command",
    "add_inspect_command",
    "add_launch_command",
    "add_ledger_command",
    "add_message_command",
    "add_metrics_command",
    "add_plan_commands",
    "add_plans_commands",
    "add_playbook_commands",
    "add_reroute_command",
    "add_run_command",
    "add_status_command",
    "add_task_commands",
    "add_workbench_commands",
    "agents_context",
    "approval_recovery",
    "approval_refusal",
    "archive_retry_allowed",
    "archive_retry_refusal",
    "assignment_of",
    "attempt_pattern",
    "attempt_trail",
    "attention",
    "await_lock_path",
    "await_wake",
    "bind",
    "block",
    "brief",
    "brief_for",
    "bullets",
    "build_parser",
    "cell",
    "check_commit",
    "checked_free",
    "checked_packet",
    "checked_route",
    "checked_texts",
    "checkout_snapshot",
    "checkpoint",
    "claim",
    "collection",
    "compaction_text",
    "complete_person_ticket",
    "context_levels",
    "context_samples",
    "context_text",
    "context_verdict",
    "contracts",
    "copy",
    "crash_line",
    "current_task",
    "decide",
    "deliver_notes",
    "decided",
    "decision_version",
    "describe",
    "dispatch",
    "drive",
    "drive_locked",
    "driver_gone",
    "enter_plan_state",
    "events",
    "evidence",
    "failure_line",
    "findings_text",
    "finish_lines",
    "foreign_attempt",
    "forwarded",
    "ci_process",
    "LocalCi",
    "ROW",
    "SCRIPT",
    "STATUS_STATE",
    "STATUS_TEXT",
    "command_of",
    "last_verdict",
    "require_command",
    "tail_lines",
    "terminal_rows",
    "gh_process",
    "head_of",
    "invariants",
    "is_agent",
    "is_done",
    "is_yaml",
    "item_text",
    "failed_steps",
    "last_mark",
    "launch",
    "ledger",
    "ledgers",
    "legacy_imports",
    "legacy_markdown_view",
    "live_terminals",
    "load_approved",
    "lock_held",
    "log_tail",
    "machine_levels",
    "machine_minutes",
    "main",
    "merge_state",
    "merged_snapshot",
    "merged_snapshot_of",
    "message",
    "metrics",
    "metrics_table",
    "named_collection",
    "narrate",
    "newest_attempts",
    "next_path",
    "normalise_check",
    "now",
    "numbered",
    "open_attempt",
    "orchestration_playbook",
    "owned_collections",
    "owned_paths",
    "owned_scope",
    "pane_name",
    "pending",
    "plan_home",
    "plan_slug",
    "plan_state_of",
    "plan_status",
    "re",
    "read_decision",
    "read_hand_in",
    "read_verdict",
    "read_json",
    "read_ledger_file",
    "read_repo_config",
    "readable_request",
    "ready",
    "rebuild_evidence",
    "rebuild_metrics",
    "reference",
    "render",
    "release",
    "render_status",
    "repo_config",
    "repo_key",
    "repo_playbook",
    "repo_root",
    "report_facts",
    "report_crash",
    "request_kinds",
    "requests_text",
    "reported_attempt",
    "require",
    "require_completable",
    "require_report",
    "require_yaml",
    "resolve_runtime",
    "review_brief",
    "rereview_text",
    "reroute",
    "review_rounds",
    "review_starts",
    "round_text",
    "rulebook",
    "routed",
    "routes",
    "run",
    "run_cli",
    "run_dir_of",
    "run_finished",
    "run_lock",
    "run_lock_path",
    "runtime_call",
    "runtime_process",
    "satisfied",
    "scenario_number",
    "short",
    "show",
    "snapshot_dir",
    "snapshot_of",
    "split_row",
    "split_status",
    "state_layout",
    "step_failed",
    "subprocess",
    "sum_usage",
    "sweep",
    "take_wake",
    "task_summary",
    "task_text",
    "tdd_instruction",
    "tdd_skill_path",
    "terminal_gone",
    "time",
    "time_text",
    "timeutil",
    "unique_checks",
    "unit_task_md",
    "unit_attempt",
    "unit_attempts",
    "unit_summary",
    "unreadable_decision",
    "verify",
    "whole",
    "workbench",
    "worker_name",
    "write_atomic",
    "yaml_plan",
    "ANSWERS",
    "CLOSED",
    "GONE",
    "LEFT_STANDING",
    "PERMISSION_LOG",
    "PROMPTS",
    "answer_prompt",
    "answerable_prompt",
    "at_a_prompt",
    "attend_prompts",
    "expire_prompts",
    "give_answer",
    "booked",
    "leads_answer",
    "open_prompt",
    "open_prompts",
    "prompt_shown",
    "settle_prompt",
]

import copy
import re
import subprocess
import time
from pathlib import Path
from typing import Any

from .. import approval_recovery as approval_recovery
from .. import config as repo_config
from .. import contracts as contracts
from .. import events as events
from .. import evidence as evidence
from .. import invariants as invariants
from .. import ledger as ledgers
from .. import narrate as narrate
from .. import plan as yaml_plan
from .. import routes as routes
from .. import timeutil as timeutil
from .. import verify as verify
from .. import workbench as workbench
from ..invariants import PARKED as PARKED
from ..invariants import checked_write as ledger
from ..invariants import next_path as next_path
from ..plan import PlanError as PlanError
from ..report_rules import require as require
from ..report_rules import require_report as require_report
from ..runtime_client import approval_refusal as approval_refusal
from .acceptance import Acceptance as Acceptance
from .acceptance import acceptance_context as acceptance_context
from .answers import ARCHIVE_MENU as ARCHIVE_MENU
from .answers import ARCHIVE_REBUILDS as ARCHIVE_REBUILDS
from .answers import ATTEMPT_LETTERS as ATTEMPT_LETTERS
from .answers import DECISION_KEYS as DECISION_KEYS
from .answers import FAILURE_LINE as FAILURE_LINE
from .answers import Answers as Answers
from .answers import IntentUnsettled as IntentUnsettled
from .answers import Unreadable as Unreadable
from .answers import attempt_pattern as attempt_pattern
from .answers import decide as decide
from .answers import decided as decided
from .answers import decision_version as decision_version
from .answers import failure_line as failure_line
from .answers import foreign_attempt as foreign_attempt
from .answers import read_decision as read_decision
from .answers import readable_request as readable_request
from .answers import unreadable_decision as unreadable_decision
from .archive import DRIVER_ID as DRIVER_ID
from .archive import PARK_ASK_EVERY as PARK_ASK_EVERY
from .archive import PARK_ASK_FIRST as PARK_ASK_FIRST
from .archive import YAML_ARCHIVE_ACCEPTANCE as YAML_ARCHIVE_ACCEPTANCE
from .archive import Archive as Archive
from .archive import ArchiveSurface as ArchiveSurface
from .archive import crash_line as crash_line
from .archive import report_crash as report_crash
from .book import ARCHIVE as ARCHIVE
from .book import BACKENDS as BACKENDS
from .book import PACKET_TEXT as PACKET_TEXT
from .book import Book as Book
from .book import BookSurface as BookSurface
from .book import bind as bind
from .book import checked_free as checked_free
from .book import checked_packet as checked_packet
from .book import checked_route as checked_route
from .book import checked_texts as checked_texts
from .book import checkpoint as checkpoint
from .book import claim as claim
from .book import merged_snapshot_of as merged_snapshot_of
from .book import owned_paths as owned_paths
from .book import release as release
from .book import snapshot_of as snapshot_of
from .book import task_summary as task_summary
from .book import unit_summary as unit_summary
from .book import worker_name as worker_name
from .briefs import Briefs as Briefs
from .cli import BUILDERS as BUILDERS
from .cli import add_await_command as add_await_command
from .cli import add_complete_command as add_complete_command
from .cli import add_context_command as add_context_command
from .cli import add_decide_command as add_decide_command
from .cli import add_evidence_command as add_evidence_command
from .cli import add_inspect_command as add_inspect_command
from .cli import add_launch_command as add_launch_command
from .cli import add_ledger_command as add_ledger_command
from .cli import add_message_command as add_message_command
from .cli import add_metrics_command as add_metrics_command
from .cli import add_plan_commands as add_plan_commands
from .cli import add_plans_commands as add_plans_commands
from .cli import add_playbook_commands as add_playbook_commands
from .cli import add_reroute_command as add_reroute_command
from .cli import add_run_command as add_run_command
from .cli import add_status_command as add_status_command
from .cli import add_task_commands as add_task_commands
from .cli import add_workbench_commands as add_workbench_commands
from .cli import build_parser as build_parser
from .cli import main as main
from .cli import run_cli as run_cli
from .commands import CHECKS_WARNING as CHECKS_WARNING
from .commands import await_wake as await_wake
from .commands import complete_person_ticket as complete_person_ticket
from .commands import dispatch as dispatch
from .commands import drive as drive
from .commands import drive_locked as drive_locked
from .commands import forwarded as forwarded
from .commands import launch as launch
from .commands import legacy_markdown_view as legacy_markdown_view
from .commands import live_terminals as live_terminals
from .commands import plan_status as plan_status
from .commands import read_repo_config as read_repo_config
from .commands import rebuild_evidence as rebuild_evidence
from .commands import rebuild_metrics as rebuild_metrics
from .engine import Driver as Driver
from .facts import CONTEXT_LEVELS as CONTEXT_LEVELS
from .facts import MACHINE_LEVELS as MACHINE_LEVELS
from .facts import MACHINE_STEP as MACHINE_STEP
from .facts import OPEN as OPEN
from .facts import REQUEST_FACTS_FROM as REQUEST_FACTS_FROM
from .facts import REVIEW_FACTS_FROM as REVIEW_FACTS_FROM
from .facts import WAITING as WAITING
from .facts import agents_context as agents_context
from .facts import compaction_text as compaction_text
from .facts import context_levels as context_levels
from .facts import context_samples as context_samples
from .facts import context_text as context_text
from .facts import findings_text as findings_text
from .facts import machine_levels as machine_levels
from .facts import machine_minutes as machine_minutes
from .facts import report_facts as report_facts
from .facts import request_kinds as request_kinds
from .facts import requests_text as requests_text
from .facts import review_rounds as review_rounds
from .facts import review_starts as review_starts
from .facts import round_text as round_text
from .facts import time_text as time_text
from .findings import Findings as Findings
from .gates import STEPS as STEPS
from .gates import Gates as Gates
from .gates import step_failed as step_failed
from .handoff import FENCE as FENCE
from .handoff import read_hand_in as read_hand_in
from .handoff import read_verdict as read_verdict
from .lifecycle import Lifecycle as Lifecycle
from .lifecycle import metrics as metrics
from .lifecycle import sum_usage as sum_usage
from .local_ci import ROW as ROW
from .local_ci import SCRIPT as SCRIPT
from .local_ci import STATUS_STATE as STATUS_STATE
from .local_ci import STATUS_TEXT as STATUS_TEXT
from .local_ci import LocalCi as LocalCi
from .local_ci import command_of as command_of
from .local_ci import require_command as require_command
from .local_ci import tail_lines as tail_lines
from .notes import current_task as current_task
from .notes import deliver_notes as deliver_notes
from .notes import message as message
from .notes import terminal_rows as terminal_rows
from .permissions import ANSWERS as ANSWERS
from .permissions import CLOSED as CLOSED
from .permissions import GONE as GONE
from .permissions import LEFT_STANDING as LEFT_STANDING
from .permissions import PERMISSION_LOG as PERMISSION_LOG
from .permissions import PROMPTS as PROMPTS
from .permissions import answer_prompt as answer_prompt
from .permissions import answerable_prompt as answerable_prompt
from .permissions import at_a_prompt as at_a_prompt
from .permissions import attend_prompts as attend_prompts
from .permissions import booked as booked
from .permissions import expire_prompts as expire_prompts
from .permissions import give_answer as give_answer
from .permissions import leads_answer as leads_answer
from .permissions import open_prompt as open_prompt
from .permissions import open_prompts as open_prompts
from .permissions import prompt_shown as prompt_shown
from .permissions import settle_prompt as settle_prompt
from .playbook import brief as brief
from .playbook import brief_for as brief_for
from .playbook import finish_lines as finish_lines
from .playbook import orchestration_playbook as orchestration_playbook
from .playbook import pending as pending
from .playbook import repo_playbook as repo_playbook
from .pointers import BRIEF as BRIEF
from .pointers import TDD_SKILL_ENV as TDD_SKILL_ENV
from .pointers import TDD_SKILL_PLACES as TDD_SKILL_PLACES
from .pointers import collection as collection
from .pointers import named_collection as named_collection
from .pointers import owned_collections as owned_collections
from .pointers import owned_scope as owned_scope
from .pointers import plan_note as plan_note
from .pointers import reference as reference
from .pointers import rulebook as rulebook
from .pointers import task_text as task_text
from .pointers import tdd_instruction as tdd_instruction
from .pointers import tdd_skill_path as tdd_skill_path
from .prompts import block as block
from .prompts import bullets as bullets
from .prompts import render as render
from .prune import sweep as sweep
from .publishing import PUBLISHED_PREFIX as PUBLISHED_PREFIX
from .publishing import PUBLISHED_REFS as PUBLISHED_REFS
from .publishing import PUSH_RULES as PUSH_RULES
from .publishing import Unreachable as Unreachable
from .publishing import ci_words as ci_words
from .publishing import commit_words as commit_words
from .publishing import open_words as open_words
from .publishing import publish as publish
from .publishing import published_contract as published_contract
from .publishing import publishes as publishes
from .publishing import refresh_branch as refresh_branch
from .pull import CI_EXCERPT_CHARS as CI_EXCERPT_CHARS
from .pull import CI_STEP_LINES as CI_STEP_LINES
from .pull import Pull as Pull
from .pull import PullSurface as PullSurface
from .pull import failed_steps as failed_steps
from .pull import log_tail as log_tail
from .records import CHECK_INSTRUCTIONS as CHECK_INSTRUCTIONS
from .records import ROUTE as ROUTE
from .records import assignment_of as assignment_of
from .records import check_commit as check_commit
from .records import context_verdict as context_verdict
from .records import is_agent as is_agent
from .records import is_done as is_done
from .records import last_verdict as last_verdict
from .records import merge_state as merge_state
from .records import newest_attempts as newest_attempts
from .records import normalise_check as normalise_check
from .records import open_attempt as open_attempt
from .records import ready as ready
from .records import reported_attempt as reported_attempt
from .records import require_completable as require_completable
from .records import routed as routed
from .records import satisfied as satisfied
from .records import scenario_number as scenario_number
from .records import split_row as split_row
from .records import terminal_gone as terminal_gone
from .records import unique_checks as unique_checks
from .records import unit_attempt as unit_attempt
from .records import unit_attempts as unit_attempts
from .records import unit_task_md as unit_task_md
from .records import whole as whole
from .report import USAGE_COLUMNS as USAGE_COLUMNS
from .report import cell as cell
from .report import describe as describe
from .report import item_text as item_text
from .report import metrics_table as metrics_table
from .report import render_status as render_status
from .report import short as short
from .report import show as show
from .rerouting import reroute as reroute
from .review import attempt_trail as attempt_trail
from .review import rereview_text as rereview_text
from .review import review_brief as review_brief
from .routing import Routes as Routes
from .runtime import TREE_TIMEOUT as TREE_TIMEOUT
from .runtime import checkout_snapshot as checkout_snapshot
from .runtime import ci_process as ci_process
from .runtime import gh_process as gh_process
from .runtime import head_of as head_of
from .runtime import merged_snapshot as merged_snapshot
from .runtime import resolve_runtime as resolve_runtime
from .runtime import run as run
from .runtime import runtime_call as runtime_call
from .runtime import runtime_process as runtime_process
from .spawn import Spawning as Spawning
from .spawn import SpawnSurface as SpawnSurface
from .state import DRIVER_MARKS as DRIVER_MARKS
from .state import JsonRefusal as JsonRefusal
from .state import Refused as Refused
from .state import await_lock_path as await_lock_path
from .state import driver_gone as driver_gone
from .state import enter_plan_state as enter_plan_state
from .state import is_yaml as is_yaml
from .state import last_mark as last_mark
from .state import legacy_imports as legacy_imports
from .state import load_approved as load_approved
from .state import lock_held as lock_held
from .state import numbered as numbered
from .state import plan_home as plan_home
from .state import plan_slug as plan_slug
from .state import read_ledger_file as read_ledger_file
from .state import repo_key as repo_key
from .state import repo_root as repo_root
from .state import require_yaml as require_yaml
from .state import run_dir_of as run_dir_of
from .state import run_finished as run_finished
from .state import run_lock as run_lock
from .state import run_lock_path as run_lock_path
from .state import snapshot_dir as snapshot_dir
from .state import split_status as split_status
from .state import state_layout as state_layout
from .state import take_wake as take_wake
from .state import write_atomic as write_atomic
from .ticket_dispatch import CONTRACT as CONTRACT
from .ticket_dispatch import MATRIX as MATRIX
from .ticket_dispatch import SETUP_TIMEOUT as SETUP_TIMEOUT
from .ticket_dispatch import Dispatch as Dispatch
from .verdict import ATTENTION as ATTENTION
from .verdict import SILENT as SILENT
from .verdict import TURN_ENDED as TURN_ENDED
from .verdict import VERDICTS as VERDICTS
from .verdict import attention as attention
from .watch import ACCEPTED_STATES as ACCEPTED_STATES
from .watch import MESSAGE_TEXT_LIMIT as MESSAGE_TEXT_LIMIT
from .watch import PAYLOAD_WARNINGS as PAYLOAD_WARNINGS
from .watch import STATEMENTS as STATEMENTS
from .watch import Attention as Attention
from .watch import archive_retry_allowed as archive_retry_allowed
from .watch import archive_retry_refusal as archive_retry_refusal
from .watch import pane_name as pane_name
from .watch import plan_state_of as plan_state_of
from .watch import read_json as read_json

now = timeutil.iso
