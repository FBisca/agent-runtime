"""The one attended exception to the interactive routes' daily allowance.

One readiness check of Pi's route may launch on DAY although the day has no opening reading, so what
it spends is unknown. It excuses that missing baseline and nothing else: every other rule is read
from the same evidence as without it, and more strictly where the opening would have vouched for the
day. Nothing enables it but the operator's answer to its own dialog (interactive_triage), and the
pool records its one claim for good, in the transaction that records the launch.
"""

from datetime import datetime
from zoneinfo import ZoneInfo

from . import managed_admission as admission
from . import managed_controls as controls
from .managed_samples import decode_state, organizations_since, provider_status_at

DAY = "2026-12-24"
ZONE = "Europe/Madrid"
ROUTE = "pi-openai"
LIMITS = {"daily_limit_percent": 15, "reserve_percent": 30, "timezone": ZONE}
READING_SECONDS = 300
PHRASE = "exceed the daily allowance on " + DAY


def offered(route: str) -> bool:
    """Whether a readiness check of `route` can be approved on the exception now.

    False means the exception has nothing to say and the normal rules decide. Where a missing
    baseline of its day refuses but the exception cannot be used, it refuses and says why.
    """
    if route != ROUTE:
        return False
    with controls.control_database() as db:
        if db is None or _unopened(db) is None:
            return False
        require_unused(db)
        _standing(db)
    return True


# The three below stand in for the pool's own of the same names (managed_admission), for the check on
# the exception alone. Only the quota decision differs.
def admit_assignment(**assignment):
    return admission._admit(require_launch, **assignment)


def require_launch(db, route, recipient):
    admission.require_running(db)
    require_unused(db)
    return require_evidence(db, route, recipient)


def require_evidence(db, route, recipient, *, since=None):
    return admission._matching(db, route, recipient, _eligible_provider(db, route), since=since)


def _eligible_provider(db, route):
    """The route's evidence while a missing baseline of DAY is all that refuses it, or a refusal."""
    provider = _standing(db) if route == ROUTE else None
    if provider is None:
        admission.eligible_provider(db, route)  # names whatever refuses now
        _refuse("no missing daily baseline of %s refuses this route" % DAY)
    return provider


def require_unused(db):
    query = "SELECT 1 FROM sqlite_master WHERE name='interactive_exception'"
    if (
        db.execute(query).fetchone()
        and db.execute("SELECT 1 FROM interactive_exception").fetchone()
    ):
        raise admission.AdmissionError(
            "Interactive triage denied: exception-spent; the one attended exception was already "
            "claimed and is not repeated, however it ended. Run the check again once "
            "agent-dispatcher status shows the pi-openai daily allowance proven."
        )


def claim(db, reservation_id):
    """Spend the exception on this launch, for good, inside the transaction that records it."""
    db.execute("INSERT INTO interactive_exception VALUES (1,?,?)", (DAY, reservation_id))


def organization_evidence(reservation_id):
    """What the day's readings say of the organization, for the guest of the claimed check alone.

    None for any other reservation. It refuses once the exception no longer stands.
    """
    query = "SELECT 1 FROM interactive_exception WHERE reservation_id=?"
    with controls.control_database() as db:
        if (
            db is None
            or not admission.holds(db, reservation_id)
            or not db.execute(query, (reservation_id,)).fetchone()
        ):
            return None
        _eligible_provider(db, ROUTE)
        return organizations_since(db, ROUTE, _midnight())


def _midnight():
    """When the current day of ZONE began."""
    local = datetime.fromtimestamp(controls.time.time(), ZoneInfo(ZONE))
    return local.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def _unopened(db):
    """Pi's provider while a missing baseline of DAY refuses it, else None.

    The quota decision puts an unusable reading and a reached reserve before the missing baseline,
    so this reason means neither refuses.
    """
    now = controls.time.time()
    if datetime.fromtimestamp(now, ZoneInfo(ZONE)).date().isoformat() != DAY:
        return None
    provider = provider_status_at(db, now).get(ROUTE, {})
    missing = provider.get("quota", {}).get("reason") == "daily-baseline-missing"
    return provider if missing else None


def _standing(db):
    """_unopened's provider, or a refusal where the exception needs more than it shows."""
    provider = _unopened(db)
    if provider is None:
        return None
    configured = db.execute("SELECT config FROM quota WHERE route=?", (ROUTE,)).fetchone()
    if decode_state(configured[0]) != LIMITS:
        _refuse(
            "it needs exactly a %(daily_limit_percent)d point daily limit in %(timezone)s and a "
            "%(reserve_percent)d percent reserve" % LIMITS
        )
    refresh = "; run agent-dispatcher quota refresh --provider pi-openai"
    if provider["last_read_reason"] != "ok":  # a failed read can hide a changed account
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
            "organization or conflicts with another, so the exception cannot show whose allowance "
            "it would spend. Run the check again once the daily allowance is proven."
        )
    return provider


def _refuse(why):
    raise admission.AdmissionError(
        "Interactive triage denied: exception-inapplicable; %s. Otherwise wait until the daily "
        "allowance is proven and run the check again." % why
    )
