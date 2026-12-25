"""The hc boundary: the process a tool starts, the child it may address, the text it sends there and
the terminal it ends. Every call into hc goes through here, so a new backend replaces this module."""

import json
import os
import sqlite3
import subprocess
import time

from . import agent_runtime as lib
from . import dispatch_store
from .team_session import hc_server, lead_store, require_hc
from .tool_call import (
    SHORT_SECONDS,
    Context,
    ToolError,
    dispatch_enabled,
    legacy_wait_seconds,
    need,
    result,
    worker_name,
)


class CommandNotStarted(ToolError):
    """No terminal was opened: the command never reached the server, or its refusal proves it."""


def run(argv, env, ctx, timeout: float = SHORT_SECONDS):
    """(returncode, stdout, stderr); ToolError on a missing binary, timeout or cancel."""
    try:
        proc = subprocess.Popen(
            argv,
            env=env,
            text=True,
            errors="replace",
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except OSError as error:
        raise CommandNotStarted("cannot run %s: %s" % (argv[0], error))
    ctx.proc = proc
    deadline = time.monotonic() + timeout
    while True:
        if ctx.cancelled.is_set():
            proc.kill()
            proc.communicate()
            raise ToolError("cancelled")
        try:
            out, err = proc.communicate(timeout=0.2)
            return proc.returncode, out, err
        except subprocess.TimeoutExpired:
            if time.monotonic() > deadline:
                proc.kill()
                proc.communicate()
                raise ToolError("%s timed out after %ss" % (" ".join(argv[:2]), timeout))


def launch_refused(code, out, err):
    """Only a server refusal known to precede launch proves that no worker started."""
    if code <= 0 or (out.strip() and err.strip()):
        return False
    try:
        body = json.loads(err.strip() or out.strip())
    except ValueError:
        return False
    return (
        isinstance(body, dict)
        and set(body) == {"error"}
        and isinstance(body["error"], dict)
        and body["error"].get("kind") == "name_taken"
    )


def hc(args, env, ctx, timeout: float = SHORT_SECONDS):
    code, out, err = run(["hc"] + args, env, ctx, timeout)
    if code != 0:
        raise ToolError((err.strip() or out.strip() or "hc %s failed" % args[0]))
    return out.strip()


def discard(target, env, still_ours=lambda: True):
    """Best effort: end and remove a terminal we may have started. `still_ours` is asked before each
    effect, since the server that gave `target` can be replaced between them."""
    fresh = Context()
    for command in ("kill", "rm"):
        if not still_ours():
            return
        try:
            hc([command, target], env, fresh)
        except ToolError:
            pass


def require_child(name, env, ctx):
    _, caller = require_hc(env)
    try:
        raw = json.loads(hc(["get", name, "--json"], env, ctx))
    except ValueError:
        raise ToolError("cannot read %s" % name)
    if not caller or not isinstance(raw, dict) or raw.get("parent") != caller:
        raise ToolError("%s is not your child; refusing" % name)
    # hc parents a sub-Lead to its starter like a worker; worker calls would make it one.
    if lib.hc_role(env, raw.get("address"), raw) == "lead":
        raise ToolError(
            "%s is a sub-Lead you started, not a worker; refusing: send it a message, or stop it"
            % name
        )
    return raw


def open_child(name, program, cwd, env, ctx):
    """Start `program` in a new child of the caller's terminal and return its address, only once hc
    shows the terminal there to be that child."""
    worker_name(name)
    _, caller = require_hc(env)
    argv = ["hc", "run", "--bg", "--json", "--no-notify", "--name", name, "--cwd", cwd]
    code, out, err = run(argv + ["--parent", caller, *program], env, ctx)
    if code != 0:
        raise ToolError(err.strip() or out.strip() or "hc run failed")
    try:
        address = json.loads(out)["address"]
        shown = json.loads(hc(["get", address, "--json"], env, ctx))
    except (ValueError, KeyError, TypeError):
        raise ToolError("%s started, but hc does not say where; find it with `hc ls`" % name)
    found = tuple(map(shown.get, ("address", "parent", "name"))) if isinstance(shown, dict) else ()
    if found != (address, caller, name):
        raise ToolError(
            "%s at %s is not shown to be the child just started; look at `hc ls` and close it "
            "yourself if it is there" % (name, address)
        )
    return address


def open_lead(name, program, cwd, env, ctx):
    """Start `program` as a Lead under the caller's terminal, which goes on when the caller ends, and
    return its address. For a caller that is no agent itself: its own process stands for the session
    that starts the Lead.

    The start is recorded before hc opens the terminal, since the Lead's first call may come before
    hc answers. CommandNotStarted: nothing was opened, so the caller may open it another way."""
    worker_name(name)
    try:
        _, caller = require_hc(env)
        _, stamp = lib.process_start_stamp(os.getpid())
        if not stamp:
            raise ToolError("the process table could not be read")
        store = dispatch_store.Store(env)
        team = store.team(hc_server(env), caller, "%s:%s" % (os.getpid(), stamp))
        mark = store.team_mark()
        store.launch_lead(team, name)
    except (ToolError, OSError, dispatch_store.StoreError, sqlite3.Error) as error:
        raise CommandNotStarted("%s cannot be recorded as a Lead: %s" % (name, error)) from error
    argv = ["hc", "run", "--bg", "--json", "--no-notify", "--outlive-parent", "--parent", caller]
    code, out, err = run([*argv, "--name", name, "--cwd", cwd, "--", *program], env, ctx)
    if code != 0:
        store.end_launch(team, name)
        raise ToolError(err.strip() or out.strip() or "hc run failed")
    try:
        address = json.loads(out)["address"]
    except (ValueError, KeyError, TypeError):
        raise ToolError("%s started, but hc does not say where; find it with `hc ls`" % name)
    try:
        store.start_lead(team, name, address, mark)
    except (dispatch_store.StoreError, sqlite3.Error):
        pass  # the record of its launch stays, and by that it is a Lead too
    return address


def send(args_before, target, text, env, ctx, timeout=SHORT_SECONDS):
    worker_name(target)
    require_child(target, env, ctx)
    out = hc(["send"] + args_before + [target, text], env, ctx, timeout)
    return out


def message(arguments, env, ctx):
    to, text = need(arguments, "to", "text")
    if dispatch_enabled(env):
        actor = ctx.actor
        if actor["worker_id"]:
            store, own_team = lead_store(env, ctx)
            # A worker speaks as the Lead of its own team to its children and to the sub-Leads it started.
            if store.has_worker(own_team, to) or store.sub_lead(own_team, to):
                actor = store.actor(actor["scope"], actor["address"], None, ctx.generation)
        envelope = ctx.store.peer(actor, to, text, arguments.get("message_id"), ctx.ack)
        return result(envelope, structured=True)
    return result(send([], to, text, env, ctx) or "sent")


def type_wake(address, line, status, env):
    """Start typing the wake `line` into the Lead's own terminal at `address` and return the process:
    hc holds a send while the person has an unfinished draft, so the caller does not block on it.

    Never `--force`: without it hc refuses a blocked program, which keeps the line out of an open
    dialog. `--if idle` also refuses a program that turned working during the hold; hc matches the
    status word exactly, so a program that reads `done` takes the plain send."""
    condition = ["--if", "idle"] if status == "idle" else []
    return subprocess.Popen(
        ["hc", "send", *condition, address, line],
        env=env,
        text=True,
        errors="replace",
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )


def legacy_wait(arguments, env, ctx):
    seconds = legacy_wait_seconds(arguments)
    _, _ = require_hc(env)
    argv = ["wait", "--children", "any", "--timeout", str(seconds), "--json"]
    try:
        code, out, err = run(["hc"] + argv, env, ctx, seconds + 10)
        text = out.strip() or err.strip()
        try:
            news = {"exit": code, "news": json.loads(text)}
        except ValueError:
            news = {"exit": code, "output": text}
    except ToolError as error:
        if ctx.cancelled.is_set():
            raise
        news = {"exit": None, "output": str(error)}
    return result({"wait": news, "workers": lib.list_children("hc", env)})


def terminal_gone(error, name):
    """hc reports a missing terminal as error.kind == "not_found" (or `no terminal "<name>"`); nothing else is gone."""
    text = str(error)
    try:
        body = json.loads(text)
        info = body.get("error") if isinstance(body, dict) else None
        if isinstance(info, dict):
            return info.get("kind") == "not_found"
    except ValueError:
        pass
    return text.strip() == 'no terminal "%s"' % name
