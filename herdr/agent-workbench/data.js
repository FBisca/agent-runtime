// The mod's reads: `agent-dispatcher overview|queue --json` and `agent-orchestrator workbench plan`, and their answers.
// Nothing here imports Herdr (`exec` is handed in), so `node --test` drives it with a fake.
//
// What it guarantees: a fixed argv per command (never a shell, the plan path is one argument), at most one run of each
// command in flight, and an answer for a plan no longer open is dropped. It writes nothing: these three reads are the
// only commands it knows.
import { readOverview, readPlan, readQueue } from "./model.js";

export const COMMAND = "agent-orchestrator";
export const DISPATCHER = "agent-dispatcher";
// The watcher is the fast path; the timer is the net for a change it did not see (another repository's plan file, a
// watch that ended).
export const FALLBACK_MS = 30000;
// Longer than an overview or a plan takes to load (both run git), shorter than the fallback: a hung command shows as
// a timeout.
export const TIMEOUT_MS = 20000;
// The queue is read from GitHub, one request per repository.
export const QUEUE_TIMEOUT_MS = 60000;
// How often changes the watcher saw are turned into one fetch: a running driver writes its ledger many times a second.
export const FLUSH_MS = 2000;

export const overviewArgv = () => ["overview", "--json"];
export const queueArgv = () => ["queue", "--json"];
/**
 * @param {string} path
 * @param {string | null} [repo]
 */
export const planArgv = (path, repo = null) => ["workbench", "plan", path, "--json", ...(repo ? ["--repo", repo] : [])];

// At most one run of `job` at a time; however often it is asked for meanwhile, one more follows. `notify` is only used
// by the call that starts the run.
function singleFlight(job) {
  let running = null;
  let queued = false;
  return (notify = () => {}) => {
    if (running) {
      queued = true;
      return running;
    }
    running = (async () => {
      try {
        do {
          queued = false;
          await job(notify);
        } while (queued);
      } finally {
        running = null;
      }
    })();
    return running;
  };
}

const settled = (answer) => (answer.ok ? { status: "ok", value: answer.value } : { status: "error", error: answer.error });

export function createData({ exec }) {
  let overview = { status: "loading" };
  let queue = { status: "unread" };
  let selected = null; // {repo, path} of the plan the person opened; null while home shows
  const answers = new Map(); // repo and path -> {status, value | error}: one plan's error never hides another plan
  let dirty = false;

  async function call(command, argv, options) {
    try {
      return await exec(command, argv, options);
    } catch (error) {
      return { thrown: String(error?.message ?? error) };
    }
  }

  const keyOf = ({ repo, path }) => `${repo}\u0000${path}`;

  const readOverviewOnce = singleFlight(async (notify) => {
    overview = settled(readOverview(await call(DISPATCHER, overviewArgv(), { timeout: TIMEOUT_MS })));
    notify();
  });

  const readPlanOnce = singleFlight(async (notify) => {
    const asked = selected;
    if (!asked) return;
    // A shared plans repository can hold the file, but the listed project owns its ledger.
    const answer = readPlan(await call(COMMAND, planArgv(asked.path, asked.repo), { cwd: asked.repo, timeout: TIMEOUT_MS }));
    if (selected !== asked) return; // another plan was opened meanwhile: this answer is old
    answers.set(keyOf(asked), settled(answer));
    notify();
  });

  const readQueueOnce = singleFlight(async (notify) => {
    queue = settled(readQueue(await call(DISPATCHER, queueArgv(), { timeout: QUEUE_TIMEOUT_MS })));
    notify();
  });

  const refresh = (notify) => Promise.all([readOverviewOnce(notify), readPlanOnce(notify)]);

  return {
    /** The person opened a plan (`{repo, path}`), or went home (null). */
    select(plan) {
      selected = plan ? { repo: plan.repo, path: plan.path } : null;
    },

    /** Read the overview and the open plan. `notify` is called as answers are applied. */
    refresh,

    /** Read the open plan alone. */
    readPlan: (notify) => readPlanOnce(notify),

    /** GitHub is read only when this is called: when the panel starts and when the person presses refresh. */
    readQueue: (notify) => readQueueOnce(notify),

    /** Something changed (the watcher saw it): remembered, fetched at the next `flush`. */
    touch() {
      dirty = true;
    },

    flush(notify) {
      if (!dirty) return Promise.resolve();
      dirty = false;
      return refresh(notify);
    },

    state() {
      const plan = selected ? answers.get(keyOf(selected)) ?? { status: "loading" } : null;
      return { overview, queue, selected, plan };
    },
  };
}

/** Calls `onChange` each time `watch(dir)` reports a change, until the watch ends (it rejects). */
export async function watchLoop(watch, dir, onChange) {
  try {
    for (;;) {
      await watch(dir);
      onChange();
    }
  } catch {
    // The watch ended (the folder is gone, or the tree is too big to watch): the fallback timer carries on.
  }
}
