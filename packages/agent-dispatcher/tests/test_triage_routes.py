"""The triage route preview, at the command's entry point over the runtime's real control store."""

import json

import pytest
from agent_dispatcher import cli, controls, triage_routes
from agent_runtime import agent_runtime as runtime
from agent_runtime import managed_controls

pytestmark = [pytest.mark.integration, pytest.mark.spec("Triage route selection")]

# Midday, so that a daily allowance can have opened at this local midnight.
MIDNIGHT = 1_780_012_800.0
NOW = MIDNIGHT + 43_200
PROVIDERS = {"claude-code": "claude", "pi-openai": "codex"}
SONNET = "claude-code/claude-sonnet-5-6"
HAIKU = "claude-code/claude-haiku-5-5"
SOL = "pi-openai/openai-codex/gpt-6.1-sol"
TERRA = "pi-openai/openai-codex/gpt-6.1-terra"


@pytest.fixture
def pool(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(runtime, "ps_entry", lambda _pid: (1, "/bin/sh"))
    clock = [NOW]
    monkeypatch.setattr(managed_controls.time, "time", lambda: clock[0])
    managed_controls.configure_sampling(
        {
            route: {"provider": name, "account": "operator@example.invalid", "max_age_seconds": 900}
            for route, name in PROVIDERS.items()
        }
    )

    def reading(route, *, weekly, short=0, at=NOW, sample=True, reason="collector-failed"):
        clock[0] = at
        managed_controls.publish_observation(
            route,
            {
                "provider": PROVIDERS[route],
                "account": "operator@example.invalid",
                "observed_at": at,
                "short": {"used_percent": short, "window_minutes": 300, "resets_at": at + 7200},
                "weekly": {
                    "used_percent": weekly,
                    "window_minutes": 10080,
                    "resets_at": NOW + 86_400,
                },
            }
            if sample
            else None,
            started_at=at,
            reason=reason,
        )
        clock[0] = NOW

    return reading


def policies(claude=None, pi=None):
    managed_controls.configure_quota(
        {
            "claude-code": claude or {"reserve_percent": 10},
            "pi-openai": pi or {"reserve_percent": 10},
        }
    )


def run(capsys, *options):
    code = cli.main(["triage-route", *options])
    out, err = capsys.readouterr()
    return code, out, err


def previewed(capsys, *options):
    code, out, err = run(capsys, *options, "--json")
    assert (code, err) == (0, ""), err
    return json.loads(out)


def chosen(route):
    return f"{route.get('provider')}/{route.get('model')}@{route.get('effort')}"


DAILY = {"daily_limit_percent": 10, "timezone": "UTC"}


@pytest.mark.parametrize(
    "claude, pi, winner, headroom",
    [
        # 40 of the 90 points above a 10% reserve beat 15 of 60, though Pi holds more weekly.
        (
            ({"reserve_percent": 10}, [{"weekly": 50}]),
            ({"reserve_percent": 40}, [{"weekly": 45}]),
            SONNET,
            [40 / 90, 15 / 60],
        ),
        # A nearly full short window is Claude's tightest constraint.
        (
            ({"reserve_percent": 10}, [{"weekly": 5, "short": 81}]),
            ({"reserve_percent": 10}, [{"weekly": 45}]),
            SOL,
            [45 / 90, 9 / 90],
        ),
        # Pi has all but one point of its daily allowance spent, with its reserve far away.
        (
            ({"reserve_percent": 10}, [{"weekly": 50}]),
            (
                {**DAILY, "reserve_percent": 10},
                [{"weekly": 1, "at": MIDNIGHT}, {"weekly": 10}],
            ),
            SONNET,
            [40 / 90, 1 / 10],
        ),
        # A daily allowance alone is measured against itself.
        (
            (DAILY, [{"weekly": 20, "at": MIDNIGHT}, {"weekly": 22}]),
            ({"reserve_percent": 10}, [{"weekly": 45}]),
            SONNET,
            [8 / 10, 45 / 90],
        ),
        # Equal headroom goes to the first provider by name.
        (
            ({"reserve_percent": 10}, [{"weekly": 45}]),
            ({"reserve_percent": 10}, [{"weekly": 45}]),
            SONNET,
            [45 / 90, 45 / 90],
        ),
    ],
    ids=["relative-not-raw", "short-window", "daily-tightest", "daily-only", "tie"],
)
def test_the_eligible_route_with_most_relative_headroom_is_previewed(
    pool, capsys, claude, pi, winner, headroom
):
    policies(claude[0], pi[0])
    for route, (_, readings) in (("claude-code", claude), ("pi-openai", pi)):
        for reading in readings:
            pool(route, **reading)
    before = managed_controls.operator_request("status")
    route = previewed(capsys)
    assert (route.get("tier"), chosen(route)) == ("regular", f"{winner}@high")
    assert [row["headroom"] for row in route["candidates"]] == pytest.approx(
        sorted(headroom, reverse=True)
    )
    assert route["candidates"][0]["route"] == f"{winner}@high"
    assert previewed(capsys) == route, "the same evidence ranks the same way"
    assert managed_controls.operator_request("status") == before, "a preview reserves nothing"


@pytest.mark.parametrize(
    "weekly, winner",
    [({"claude-code": 20, "pi-openai": 60}, HAIKU), ({"claude-code": 60, "pi-openai": 20}, TERRA)],
    ids=["claude", "pi"],
)
def test_the_simple_tier_ranks_haiku_and_terra_at_medium_effort(pool, capsys, weekly, winner):
    policies()
    for route, used in weekly.items():
        pool(route, weekly=used)
    route = previewed(capsys, "--difficulty", "simple")
    assert chosen(route) == f"{winner}@medium"
    assert {row["route"] for row in route["candidates"]} == {f"{HAIKU}@medium", f"{TERRA}@medium"}


def defaults_file(tmp_path, content):
    path = tmp_path / "config" / "agent-dispatcher" / "triage-routes.json"
    path.parent.mkdir(parents=True)
    path.write_text(content if isinstance(content, str) else json.dumps(content))
    return path


def test_local_triage_defaults_replace_a_tiers_routes(pool, capsys, tmp_path):
    policies()
    pool("claude-code", weekly=10)
    pool("pi-openai", weekly=50)
    defaults_file(tmp_path, {"regular": [f"{SOL}@xhigh"]})
    route = previewed(capsys)
    assert chosen(route) == f"{SOL}@xhigh", "Claude is left out of the operator's regular tier"
    assert [row["route"] for row in route["candidates"]] == [f"{SOL}@xhigh"]
    simple = previewed(capsys, "--difficulty", "simple")
    assert chosen(simple) == f"{HAIKU}@medium", "an omitted tier keeps the built-in routes"


@pytest.mark.parametrize(
    "content, named",
    [
        ("{", "not JSON"),
        ([], "an object"),
        ({"complex": []}, "an object"),
        ({"regular": []}, "a list of routes"),
        ({"regular": f"{SOL}@high"}, "a list of routes"),
        ({"regular": [f"{SOL}@high", f"{SOL}@low"]}, "one route per provider"),
        ({"regular": ["pi-openai/openai-codex/gpt-6.3-astra@high"]}, "not approved"),
        ({"simple": [f"{SONNET}@medium"]}, "not approved"),
        ({"regular": [f"{SONNET}@ultra"]}, "effort ultra is not supported"),
    ],
)
def test_invalid_local_defaults_are_refused_instead_of_ignored(
    pool, capsys, tmp_path, content, named
):
    policies()
    pool("claude-code", weekly=10)
    path = defaults_file(tmp_path, content)
    code, out, err = run(capsys)
    assert (code, out) == (2, ""), out
    assert named in err and str(path) in err


@pytest.mark.parametrize(
    "options, override",
    [
        ([], f"{SOL}@medium"),
        ([], f"{SONNET}@max"),
        (["--difficulty", "simple"], f"{TERRA}@low"),
    ],
)
def test_an_override_is_reviewed_exactly_and_lasts_one_run(
    pool, capsys, tmp_path, options, override
):
    policies()
    pool("claude-code", weekly=10)
    pool("pi-openai", weekly=80)
    ranked = previewed(capsys, *options)
    route = previewed(capsys, *options, "--route", override)
    assert chosen(route) == override
    assert route["chosen_by"] == "override"
    assert [row["route"] for row in route["candidates"]] == [override]
    provider, _, rest = override.partition("/")
    model, _, effort = rest.partition("@")
    code, out, err = run(capsys, *options, "--route", override)
    assert (code, err) == (0, "")
    assert {f"Provider: {provider}", f"Model: {model}", f"Effort: {effort}"} <= set(
        out.splitlines()
    )
    assert previewed(capsys, *options) == ranked, "the next run ranks the defaults again"
    assert not (tmp_path / "config").exists(), "an override is never saved"


@pytest.mark.parametrize(
    "override, named",
    [
        (SONNET, "provider/model@effort"),
        ("claude-sonnet-5-6@high", "provider/model@effort"),
        ("bedrock/claude-sonnet-5-6@high", "not approved"),
        ("claude-code/sonnet@high", "not approved"),
        ("claude-code/claude-opus-5-6@high", "not approved"),
        ("pi-openai/openai-codex/gpt-6.3-astra@high", "not approved"),
        (f"{HAIKU}@high", "--difficulty simple"),
        (f"{SONNET}@ultra", "effort ultra is not supported"),
        (f"{SOL}@minimal", "effort minimal is not supported"),
    ],
)
def test_an_invalid_override_is_refused_without_a_substitute(pool, capsys, override, named):
    policies()
    pool("claude-code", weekly=10)
    pool("pi-openai", weekly=10)
    code, out, err = run(capsys, "--route", override)
    assert (code, out) == (2, ""), out
    assert named in err


def held(pool):
    pool("pi-openai", weekly=95)


def unread(pool):
    pool("pi-openai", weekly=10, at=NOW - 60)
    pool("pi-openai", weekly=10, sample=False, reason="identity-mismatch")


def stale(pool):
    pool("pi-openai", weekly=10, at=NOW - 3600)


def unsampled(pool):
    pass


@pytest.mark.parametrize(
    "condition, named",
    [
        (held, "weekly-reserve-reached"),
        (unread, "latest-read-failed (identity-mismatch)"),
        (stale, "sample-stale"),
        (unsampled, "no-sample"),
    ],
)
def test_an_ineligible_route_is_never_replaced_and_its_limit_is_named(
    pool, capsys, condition, named
):
    policies()
    pool("claude-code", weekly=10)
    condition(pool)
    code, out, err = run(capsys, "--route", f"{SOL}@high")
    assert (code, out) == (2, ""), out
    assert "pi-openai" in err and named in err and "claude-code" not in err
    assert chosen(previewed(capsys)) == f"{SONNET}@high", "ranking leaves the ineligible one out"


def test_a_route_closed_to_this_run_is_named_and_never_ranked(pool):
    policies()
    pool("claude-code", weekly=10)  # more headroom than Pi, so ranking alone would take it
    pool("pi-openai", weekly=50)
    closed = {"claude-code": "clearance-pending"}

    route = triage_routes.resolve("regular", None, closed)

    assert chosen(route) == f"{SOL}@high"
    assert {"route": f"{SONNET}@high", "reason": "route-closed"} in route["candidates"]
    with pytest.raises(triage_routes.Refused, match="override is not eligible.*clearance-pending"):
        triage_routes.resolve("regular", f"{SONNET}@high", closed)


def test_a_spent_window_is_ineligible_even_where_no_reserve_holds_it(pool, capsys):
    policies(pi=DAILY)
    pool("pi-openai", weekly=10, at=MIDNIGHT)
    pool("pi-openai", weekly=11, short=100)
    code, out, err = run(capsys, "--route", f"{SOL}@high")
    assert (code, out) == (2, ""), out
    assert "allowance-exhausted" in err


def test_with_no_eligible_route_every_limit_is_named(pool, capsys):
    policies(claude={"enabled": False})
    pool("claude-code", weekly=10)
    pool("pi-openai", weekly=95)
    code, out, err = run(capsys)
    assert (code, out) == (2, ""), out
    assert "no eligible regular triage route" in err
    assert "claude-code: route-opted-out" in err
    assert "pi-openai: weekly-reserve-reached" in err


def test_a_runtime_that_reports_no_headroom_is_not_ranked(pool, capsys, monkeypatch):
    policies()
    pool("claude-code", weekly=10)
    status = controls.request("status")
    for provider in status["providers"].values():
        provider["quota"].pop("headroom", None)
    monkeypatch.setattr(controls, "request", lambda _action: status)
    code, out, err = run(capsys)
    assert (code, out) == (2, ""), out
    assert "upgrade agent-runtime" in err


@pytest.mark.parametrize("fault", ["unreadable", "relative-config-home"])
def test_defaults_that_cannot_be_trusted_to_be_the_operators_are_refused(
    pool, capsys, tmp_path, monkeypatch, fault
):
    policies()
    pool("claude-code", weekly=10)
    if fault == "unreadable":
        (tmp_path / "config" / "agent-dispatcher" / "triage-routes.json").mkdir(parents=True)
    else:
        monkeypatch.setenv("XDG_CONFIG_HOME", "config")
    code, out, err = run(capsys)
    assert (code, out) == (2, ""), out
    named = "cannot be read" if fault == "unreadable" else "XDG_CONFIG_HOME must be absolute"
    assert named in err
