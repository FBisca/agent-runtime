"""Pi's synthetic test budget: the one way past the interactive routes' daily allowance.

SESSIONS readiness checks of Pi's route, for good and not per day, may run on a day with no opening
reading, so what they spend is unknown. The budget excuses that missing baseline and nothing else:
every other rule is read from the same evidence as without it, and more strictly where the opening
would have vouched for the day. Only the operator's answer to the check's own dialog
(interactive_triage) uses it, each time anew.

A check holds the pool's shared slot from its launch, so no two run at once. Its session is counted
by `count`, in the transaction that looks at the evidence for the last time before the guest could
send anything, and nothing gives it back. A verified check of the route closes what is left.
"""

from datetime import datetime
from zoneinfo import ZoneInfo

from . import managed_admission as admission
from . import managed_controls as controls
from .managed_samples import decode_state, organizations_since, provider_status_at

SESSIONS = 2
ROUTE = "pi-openai"
READING_SECONDS = 300
# The loosest configured quota rules it can be used under.
DAILY_LIMIT, RESERVE, ZONE = 15, 30, "Europe/Madrid"


def offered(route: str) -> int | None:
    """How many sessions are left for a readiness check of `route` that needs one now.

    None means the budget has nothing to say and the normal rules decide. Where only a missing
    baseline refuses but the budget cannot be used, it refuses and says why.
    """
    if route != ROUTE:
        return None
    with controls.control_database() as db:
        if db is None or _unopened(db) is None:
            return None
        left = _require_left(db)
        _standing(db)
        return left


# The three below stand in for the pool's own of the same names (managed_admission), for a check on
# the budget alone. Only the quota decision differs.
def admit_assignment(**assignment):
    return admission._admit(require_launch, **assignment)


def require_launch(db, route, recipient):
    admission.require_running(db)
    _require_left(db)
    return require_evidence(db, route, recipient)


def require_evidence(db, route, recipient, *, since=None, running=False):
    return admission._matching(
        db, route, recipient, _eligible_provider(db, running), since=since, running=running
    )


def count(db, reservation_id):
    """Use one session on this check, for good, inside the caller's transaction, or refuse."""
    _require_left(db)
    db.execute(
        "INSERT INTO interactive_budget SELECT COUNT(*)+1,? FROM interactive_budget",
        (reservation_id,),
    )


def organization_evidence(reservation_id):
    """What the day's readings say of the organization, for the guest of a check on the budget.

    None once it no longer holds the pool. It refuses once the evidence no longer stands.
    """
    with controls.control_database() as db:
        if db is None or not admission.holds(db, reservation_id):
            return None
        _eligible_provider(db)
        return organizations_since(db, ROUTE, _midnight())


def _require_left(db) -> int:
    """How many sessions are left, or a refusal when there is none."""
    tables = {name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    verified = "SELECT 1 FROM interactive_check WHERE route=? AND state='verified'"
    used = 0
    if "interactive_budget" in tables:  # a pool no writer has upgraded yet has counted none
        used = db.execute("SELECT COUNT(*) FROM interactive_budget").fetchone()[0]
    if "interactive_check" in tables and db.execute(verified, (ROUTE,)).fetchone():
        why = "a readiness check of Pi was already verified"
    elif used >= SESSIONS:
        why = "its %d synthetic sessions were used, however they ended" % SESSIONS
    else:
        return SESSIONS - used
    raise admission.AdmissionError(
        "Interactive triage denied: budget-closed; %s, and the test budget is never renewed. Run "
        "the check again once agent-dispatcher status shows the pi-openai daily allowance proven."
        % why
    )


def _eligible_provider(db, running=False):
    """Pi's evidence while the normal rules, or a missing baseline alone, allow it, or a refusal."""
    return _standing(db, running) or admission.eligible_provider(db, ROUTE)


def _midnight():
    """When the current day of ZONE began."""
    local = datetime.fromtimestamp(controls.time.time(), ZoneInfo(ZONE))
    return local.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def _unopened(db):
    """Pi's provider while a missing daily baseline refuses it, else None.

    The quota decision puts an unusable reading and a reached reserve before the missing baseline,
    so this reason means neither refuses.
    """
    provider = provider_status_at(db, controls.time.time()).get(ROUTE, {})
    missing = provider.get("quota", {}).get("reason") == "daily-baseline-missing"
    return provider if missing else None


def _standing(db, running=False):
    """_unopened's provider, or a refusal where the budget needs more than it shows."""
    provider = _unopened(db)
    if provider is None:
        return None
    # Its daily limit is known to be configured: only one can lack a baseline.
    configured = db.execute("SELECT config FROM quota WHERE route=?", (ROUTE,)).fetchone()
    policy = decode_state(configured[0])
    if (
        policy["timezone"] != ZONE
        or policy["daily_limit_percent"] > DAILY_LIMIT
        or policy.get("reserve_percent", 0) < RESERVE
    ):
        _refuse(
            "it needs a daily limit of at most %d points in %s and a reserve of at least %d percent"
            % (DAILY_LIMIT, ZONE, RESERVE)
        )
    refresh = "; run agent-dispatcher quota refresh --provider pi-openai"
    if not admission.read_stands(provider, running):  # a failed read can hide a changed account
        _refuse("the latest read failed (%s)%s" % (provider["last_read_reason"], refresh))
    if provider["observation"]["observed_at"] < _midnight():
        _refuse("there is no reading of today" + refresh)
    if provider["age_seconds"] > READING_SECONDS:
        _refuse("the reading is older than %d seconds%s" % (READING_SECONDS, refresh))
    # No opening vouches for the day, so all of its readings have to be of a person's own account.
    named = organizations_since(db, ROUTE, _midnight())
    if named is None or any(named.values()):
        raise admission.AdmissionError(
            "Interactive triage denied: organization-unverified; a reading of today names an "
            "organization or conflicts with another, so the test budget cannot show whose allowance "
            "it would spend. Run the check again once the daily allowance is proven."
        )
    return provider


def _refuse(why):
    raise admission.AdmissionError(
        "Interactive triage denied: budget-inapplicable; %s. Otherwise wait until the daily "
        "allowance is proven and run the check again." % why
    )
