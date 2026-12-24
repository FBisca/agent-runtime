"""One Dispatcher row per interactive assignment. No prompts, approvals or issue text."""

from contextlib import contextmanager

from . import managed_controls as controls


def register(job, child):
    with controls.control_database(write=True) as db:
        db.execute(
            "INSERT INTO interactive_jobs(assignment_id,repository,number,route,child,phase) "
            "VALUES (?,?,?,?,?,'preparing')",
            (job["assignment_id"], job["repository"], job["number"], job["route"], child),
        )


def opened(assignment, address):
    # Only the parent has verified the HC address. The child may already have advanced.
    with controls.control_database(write=True) as db:
        db.execute(
            "UPDATE interactive_jobs SET address=? WHERE assignment_id=?", (address, assignment)
        )


def phase(assignment, state, request=None):
    with controls.control_database(write=True) as db:
        db.execute(
            "UPDATE interactive_jobs SET phase=?,request=? WHERE assignment_id=?",
            (state, request, assignment),
        )


@contextmanager
def attending(assignment):
    try:
        yield
    except BaseException:
        with controls.control_database(write=True) as db:
            db.execute(
                "UPDATE interactive_jobs SET phase=CASE WHEN cancelled THEN 'cancelled' "
                "WHEN phase='approval' THEN 'cancelled' ELSE 'failed' END, request=NULL "
                "WHERE assignment_id=?",
                (assignment,),
            )
        raise
    else:
        phase(assignment, "completed")


def retained(assignment):
    with controls.control_database(write=True) as db:
        db.execute("UPDATE interactive_jobs SET result=1 WHERE assignment_id=?", (assignment,))


def stop(assignment):
    """Ask the live supervisor to shut down. Never signal a terminal or free its slot."""
    controls.require_operator()
    with controls.control_database(write=True) as db:
        changed = db.execute(
            "UPDATE interactive_jobs SET cancelled=1 WHERE assignment_id=? "
            "AND phase IN ('investigating','collecting') AND cancelled=0",
            (assignment,),
        )
        if not changed.rowcount:
            raise controls.ControlError("That job is no longer running. Refresh Dispatcher.")


def require_active(db, assignment):
    if db.execute(
        "SELECT 1 FROM interactive_jobs WHERE assignment_id=? AND cancelled=1", (assignment,)
    ).fetchone():
        raise controls.ControlError("cancelled; stopped from Dispatcher")


def status():
    with controls.control_database() as db:
        if (
            db is None
            or not db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='interactive_jobs'"
            ).fetchone()
        ):
            return {}
        rows = db.execute(
            "SELECT j.assignment_id,j.repository,j.number,j.route,j.child,j.address,j.phase,"
            "j.request,j.result,j.cancelled,EXISTS (SELECT 1 FROM reservations r WHERE "
            "r.assignment_id=j.assignment_id AND r.state='reserved') AS held "
            "FROM interactive_jobs j ORDER BY j.rowid DESC"
        )
        keys = [field[0] for field in rows.description]
        jobs = [dict(zip(keys, row)) for row in rows]
    for job in jobs:
        if job["held"] and job["phase"] in ("failed", "cancelled", "completed"):
            job["phase"] = "blocked"
    return {"interactive_jobs": jobs} if jobs else {}
