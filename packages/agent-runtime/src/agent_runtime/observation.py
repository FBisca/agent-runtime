"""The read side: the runtime's status and children, the screen a collect keeps, and the usage figures
a wait attaches to the rows it returns. None of it acknowledges a report."""

import json

from . import agent_runtime as lib
from . import dispatch_store as dispatch
from . import usage
from .dispatch_read import with_progress
from .hc_boundary import hc
from .team_session import require_hc
from .tool_call import ToolError, need, result, worker_name

COLLECT_LINES = 200


HISTORY_LINES = 1000


def attach_usage(batch, env):
    """Add each returned row's measured `usage`; a row whose worker has no measurement gets no key.

    Done once, on the batch the wait returns, outside the store's transaction and the listener. The
    store budgets a worst-case dict per row, so the attached response stays under its cap.
    """
    measured = {}

    def figures(worker):
        if worker not in measured:
            try:
                measured[worker] = usage.assignment_usage(env, worker)
            except Exception:  # measuring is garnish: it never fails a wait
                measured[worker] = {}
        return measured[worker]

    for row in batch.get("assignments") or ():
        found = figures(row.get("name")).get(row.get("assignment_id"))
        if found:
            row["usage"] = found


def collect(arguments, env, ctx):
    (name,) = need(arguments, "name")
    worker_name(name)
    require_hc(env)
    try:
        app = lib.hc_app(json.loads(hc(["get", name, "--json"], env, ctx)))
    except ValueError:
        app = None
    screen = hc(["read", name, "--lines", str(HISTORY_LINES)], env, ctx)
    block = lib.last_prompt_block(screen, app) if app else []
    lines = block or screen.splitlines()  # unknown CLI or no task prompt: the whole screen
    return result("\n".join(lines[-COLLECT_LINES:]))


def status(arguments, env, _ctx):
    (name,) = need(arguments, "name")
    return result(lib.status(lib.resolve(env)["runtime"], name, env))


def status_progress(record, name, ctx):
    """A dispatch `status` result with the progress reports of `name`'s assignment, or None when the
    caller leads no worker of that name that reported any. A worker leads only its own children."""
    actor = ctx.actor
    team = actor["team_id"]
    if actor["worker_id"]:
        team = ctx.store.owned_team(actor["scope"], actor["address"], ctx.generation)
    reports = ctx.store.progress_reports(team, name) if team else []
    return with_progress(record, reports, dispatch.MAX_BASE_BYTES) if reports else None


def list_agents(_arguments, env, ctx):
    runtime = lib.resolve(env)["runtime"]
    if runtime != "hc":
        raise ToolError("list is hc-only; use the runtime's own tools")
    leads = sub_leads(env, ctx)
    # hc lists a live sub-Lead among the caller's children too: its start edge's row stands for it.
    live = {row["name"] for row in leads if row["state"] != "stopped"}
    children = [row for row in lib.list_children(runtime, env) if row["name"] not in live]
    return result(children + leads)


def sub_leads(env, ctx):
    """The sub-Leads the caller's team started, as Leads. The store's start edges name them, since hc
    lists one as a child of the caller (or, started before sub-Leads were parented, of none); a
    stopped one stays listed as stopped. Only a call whose team the dispatch store resolved has any."""
    team = getattr(ctx, "owned_team", None)
    if not team:
        return []
    rows = []
    for edge in ctx.store.sub_leads(team):
        if not edge["active"]:
            rows.append(lib.record("hc", edge["name"], "stopped", role="lead"))
            continue
        try:
            raw = json.loads(hc(["get", edge["address"], "--json"], env, ctx))
        except (ToolError, ValueError):
            raw = None
        if (
            isinstance(raw, dict)
            and raw.get("name") == edge["name"]
            and raw.get("parent") in (None, env.get("HC_TERMINAL_ID"))
        ):
            rows.append(dict(lib.hc_record(edge["name"], raw), role="lead"))
        else:
            rows.append(lib.record("hc", edge["name"], "exited", role="lead"))
    return rows
