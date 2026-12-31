"""The leader of a run at the edges of its session: refused, silent, interrupted, failing or closed. Its
client, its terminal and the clock are made up, so that minutes pass at once."""

import contextlib
import json

import pytest
from agent_dispatcher import building, leader, planning, seat, team_board
from agent_dispatcher.planning import Failed

BUILD = "building-0123456789ab"
ASKS = "T1 asks for a decision: read it."
pytestmark = [pytest.mark.integration, pytest.mark.spec("Every step in the agent's own session")]


class World:
    """What the made-up client keeps, and what is done to it."""

    leader: leader.Leader

    def __init__(self, cli):
        self.cli, self.now, self.opened, self.typed = cli, 0.0, [], []
        self.lines: list[str] = []
        self.refuses = self.deaf = False
        self.closed: int | None = None
        self.comes: list[tuple[float, dict]] = []  # what its session says later
        self.then = lambda words: None  # what comes of a line that is typed

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds
        while self.comes and self.comes[0][0] <= self.now:
            self.lines.append(json.dumps(self.comes.pop(0)[1]))

    def start(self, program, **_how):
        if program[0] != "hc":
            self.opened.append(program[-1])
            self.closed = None
            return Program(0)
        self.typed.append(program[-1])
        if not self.refuses and not self.deaf:
            self.lines.append(json.dumps(self.user(f"<hc from='t1'>{program[-1]}</hc>")))
            self.then(program[-1])
        return Program(1 if self.refuses else 0)

    def user(self, text):
        return self.said("user", text)

    def said(self, role, text="", stop=None, why=None):
        claude = self.cli == "claude"
        message = {"role": role, "content": [{"type": "text", "text": text}] if text else []}
        if stop:
            message["stop_reason" if claude else "stopReason"] = stop
        if why:
            message["errorMessage"] = why
        more = {"isApiErrorMessage": True} if why and claude else {}
        return {"type": role if claude else "message", "message": message, **more}

    def answers(self, text="Yes."):
        return self.said("assistant", text, "end_turn" if self.cli == "claude" else "stop")

    def fails(self, why):
        return self.said("assistant", why, "error", why)

    def interrupted(self):
        if self.cli == "claude":
            return self.user("[Request interrupted by user]")
        return self.said("assistant", stop="aborted")


class Program:
    pid = 1

    def __init__(self, code):
        self.poll = lambda: code

    def kill(self):
        pass

    wait = kill


@pytest.fixture(params=["claude", "pi"])
def world(request, tmp_path, monkeypatch):
    made = World(request.param)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(leader, "time", made)
    monkeypatch.setattr(leader.subprocess, "Popen", made.start)
    monkeypatch.setattr(planning, "LOOK_SECONDS", 1.0)
    monkeypatch.setattr(planning, "_end", lambda _child: None)
    monkeypatch.setattr(planning, "_code", lambda _child, _lend: made.closed)
    monkeypatch.setattr(planning, "_terminal", lambda _run: "t1")
    monkeypatch.setattr(planning.Agent, "_client", lambda _agent, said: ([made.cli, said], {}))
    lent = contextlib.nullcontext(lambda _pid: None)
    monkeypatch.setattr(seat.triage_terminal, "lent", lambda: lent)

    def lines(agent):
        agent._kept = agent._kept or (tmp_path / "kept" if made.lines else None)
        said, made.lines = made.lines, []
        return said

    monkeypatch.setattr(planning.Agent, "_lines", lines)
    run = building.Build(BUILD, "acme/app", 7, "", made.cli)
    run.folder.mkdir(parents=True)
    run.enter("building")
    into = leader.folder(run.folder / "in")
    made.leader = leader.Leader(run, team_board.Board(BUILD), "lead", tmp_path, tmp_path, into)
    return made


@pytest.fixture
def begun(world):
    """A leader that knows its task and waits."""
    world.leader.begin("Your task.")
    world.lines += map(json.dumps, (world.user(world.opened[0]), world.answers()))
    world.leader.look()
    return world


def doing():
    board = team_board.read(BUILD)
    assert board is not None
    (row,) = board["agents"]
    return row["state"], row["doing"]


def hands(world, at, what="decision"):
    """It hands something in then, as the tool does."""
    file = world.leader._into / "1.call.json"
    real = world.sleep

    def sleep(seconds):
        real(seconds)
        if world.now >= at and not file.exists():
            file.write_text(json.dumps({"what": what, "content": {}}))

    world.leader._into.mkdir(exist_ok=True)
    world.sleep = sleep


def test_a_line_in_a_tag_of_hc_counts_as_received(begun):
    begun.then = lambda _words: begun.lines.append(json.dumps(begun.answers()))
    begun.leader.ask(ASKS)
    with pytest.raises(Failed, match="handed nothing in"):
        begun.leader.handed()
    assert begun.typed == [ASKS, *[leader.REMINDER] * 3]
    assert begun.now < 60


def test_a_terminal_at_a_prompt_is_said_and_the_build_goes_on_after_it(begun):
    begun.refuses = True
    seen = []

    def after_a_while(seconds, real=begun.sleep):
        real(seconds)
        if 200 < begun.now < 202:
            seen.append(doing())
        begun.refuses = begun.now < 3000

    begun.sleep = after_a_while
    hands(begun, 3100)
    begun.leader.ask(ASKS)
    assert begun.leader.handed() == ("decision", {})
    assert ("waiting", planning.SILENT) in seen


def test_a_client_that_never_begins_is_said_and_ends_the_build_at_last(world):
    world.deaf = True
    world.leader.begin("Your task.")
    world.leader._answers = True
    world.leader.ask(ASKS)
    with pytest.raises(Failed, match="look at its session"):
        world.leader.handed()
    assert doing() == ("waiting", planning.SILENT)
    assert world.now < planning.TURN_SECONDS + 60


def test_a_passing_error_of_its_model_ends_nothing(begun):
    begun.then = lambda _words: begun.comes.append((begun.now + 2, begun.fails("overloaded")))
    begun.comes.append((200, begun.answers("On it.")))
    hands(begun, 205)
    begun.leader.ask(ASKS)
    assert begun.leader.handed() == ("decision", {})
    assert begun.typed == [ASKS], "it is not reminded meanwhile"


def test_an_error_that_stays_is_the_reason_the_build_stops_with(begun):
    begun.then = lambda _words: begun.comes.append((begun.now + 2, begun.fails("usage limit")))
    begun.leader.ask(ASKS)
    with pytest.raises(Failed, match="the leader stopped: usage limit"):
        begun.leader.handed()
    assert begun.now > planning.ERROR_SECONDS


def test_whoever_interrupts_it_has_a_minute_with_either_client(begun):
    begun.then = lambda _words: begun.comes.append((begun.now + 2, begun.interrupted()))
    hands(begun, 50)
    begun.leader.ask(ASKS)
    assert begun.leader.handed() == ("decision", {})
    assert begun.typed == [ASKS]


def test_it_may_be_closed_twice_while_its_question_waits(begun):
    begun.leader.ask(ASKS)
    hands(begun, 1, "question")
    assert begun.leader.handed()[0] == "question"
    begun.leader.keep("The owner is asked.")
    for _ in range(2):
        begun.closed = 0
        begun.leader.look()
    assert doing() == ("waiting", "closed; opens again when it is needed")
    assert begun.opened[1:] == [""], "and it is not asked again for what it handed in"
    begun.leader.ask("The owner answered: yes.")
    assert begun.opened[2] == "The owner answered: yes."


def test_one_that_ends_before_it_kept_a_word_gets_its_task_again(world):
    world.leader.begin("Your task.")
    world.closed = 1
    world.leader.look()
    assert len(world.opened) == 2
    assert all(each.startswith("Your task.") for each in world.opened)


def test_what_it_hands_in_unasked_goes_back(begun):
    (begun.leader._into / "1.call.json").write_text('{"what": "decision", "content": {}}')
    begun.leader.look()
    said = json.loads((begun.leader._into / "1.reply.json").read_text())
    assert said == {"kept": False, "says": leader.UNASKED}


def test_one_that_waits_for_its_helper_is_not_reminded(begun):
    """The runtime wakes it with a line of its own when the helper has reported."""
    real, woken = begun.sleep, "agent-runtime: 1 event: gather complete; call receive_events"
    looked = []

    def sleep(seconds):
        real(seconds)
        if begun.now < 600:  # its helper is seen at work
            begun.leader._busy = begun.now
        elif not looked:
            looked.append(list(begun.typed))
            begun.lines += map(json.dumps, (begun.user(woken), begun.answers()))

    begun.sleep = sleep
    begun.then = lambda _words: begun.lines.append(json.dumps(begun.answers("I wait for gather.")))
    begun.leader.ask(ASKS)
    with pytest.raises(Failed, match="handed nothing in"):
        begun.leader.handed()
    assert looked == [[ASKS]], "nothing was typed while the helper worked"


def test_the_other_session_of_the_run_is_looked_after_meanwhile(begun):
    seen = []
    begun.leader.meanwhile = lambda: seen.append(begun.now)
    hands(begun, begun.now + 5)
    begun.leader.ask(ASKS)
    begun.leader.handed()
    assert len(seen) >= 5


def test_an_earlier_conversation_that_cannot_be_opened_gives_way_to_a_new_one(world):
    world.leader.resumed, world.leader._kept = True, world.leader._into
    before = world.leader._session
    world.leader.start("Your task.", "Plan it.", "Go on from there.")
    assert world.opened == ["Go on from there."], "it knows its task"
    for _ in range(2):
        world.closed = 1
        world.leader.look()
    assert world.opened[-1] == "Your task.\n\nPlan it."
    assert world.leader._session != before


def test_a_later_request_is_never_replaced_by_the_first_one(world):
    world.leader.resumed, world.leader._kept = True, world.leader._into
    world.leader.start("Your task.", "Plan it.", "Go on from there.")
    hands(world, world.now + 1, "plan")
    assert world.leader.handed() == ("plan", {})
    world.leader.settled()
    world.deaf = True
    world.leader.ask("Settle it.")
    world.closed = 1
    world.leader.look()
    world.closed = 1
    with pytest.raises(Failed, match="closed twice"):
        world.leader.look()
    assert world.opened == ["Go on from there.", "Settle it."]
