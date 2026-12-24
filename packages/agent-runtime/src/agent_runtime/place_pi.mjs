// Keeps a Pi agent in its place: every command runs in the sandbox, and every file tool stays in the
// folders the sandbox opens. place.py starts Pi with this file and names the place in its environment.
import { existsSync, readFileSync, realpathSync } from "node:fs";
import { homedir } from "node:os";
import { basename, dirname, isAbsolute, join, resolve } from "node:path";
import { createBashTool } from "@earendil-works/pi-coding-agent";

const READS = ["read", "grep", "find", "ls"];
const WRITES = ["write", "edit"];
// The sandboxed one below, and the runtime's own tools. Any other could start programs outside it.
const OTHERS = /^(?:bash|tool_search|mcp__agent-runtime__\w+)$/;

const quoted = (word) => `'${word.replaceAll("'", `'\\''`)}'`;

/** Where the path leads, with every link followed; the part that does not exist yet is kept. */
function led(path, cwd) {
  let at = path === "~" || path.startsWith("~/") ? join(homedir(), path.slice(1)) : path;
  at = isAbsolute(at) ? resolve(at) : resolve(cwd, at);
  const missing = [];
  while (!existsSync(at) && dirname(at) !== at) {
    missing.unshift(basename(at));
    at = dirname(at);
  }
  return join(realpathSync.native(at), ...missing);
}

/** This Mac's disk does not tell `.SSH` from `.ssh`, and may spell an accent in two ways. */
const plain = (path) => path.normalize("NFD").toLowerCase();
const within = (path, folders) =>
  folders.map(plain).some((folder) => plain(path) === folder || plain(path).startsWith(`${folder}/`));

/** Whether the path is, or lies in, something the place keeps as it is; a `*` stands for one name. */
function kept(place, path) {
  const names = place.kept.map((name) =>
    plain(name).split("*").map((part) => part.replace(/[.+?^${}()|[\]\\]/g, "\\$&")).join("[^/]+"));
  return new RegExp(`/(?:${names.join("|")}|\\.git$)(?:/|$)`).test(plain(path));
}

/** Why the call may not run, or undefined. The path it checked is the one the tool then gets. */
export function refusal(place, tool, input, cwd) {
  const writes = WRITES.includes(tool);
  if (OTHERS.test(tool)) return undefined;
  if (!writes && !READS.includes(tool)) return `${tool} is not one of its tools`;
  const said = input.path ?? ".";
  if (typeof said !== "string" || said.startsWith("file:")) return "write the path as plain text";
  const path = led(said, cwd);
  input.path = path;
  if (writes && !within(path, place.write)) return `${path} is outside its work folders`;
  if (writes) return within(path, place.work) && kept(place, path) ? `${path} is kept as it is in every run` : undefined;
  const closed = within(path, place.closed) && !within(path, [...place.write, ...place.read]);
  return closed ? `${path} is outside the folders it may read` : undefined;
}

export default function (pi) {
  const place = JSON.parse(readFileSync(process.env.AGENT_RUNTIME_PLACE, "utf8"));
  const bash = createBashTool(process.cwd(), {
    exposeSessionEnvironment: false,
    spawnHook: ({ command, cwd }) => ({
      command: [...place.sandbox, "-c", `. ${quoted(place.shell)}\n${command}`].map(quoted).join(" "),
      cwd,
      env: { ...place.environment, TMPDIR: "/tmp" }, // the sandbox's own socket needs a short path
    }),
  });
  const execute = (id, input, signal, update) => bash.execute(id, input, signal, update);
  pi.registerTool({ ...bash, execute });
  pi.on("tool_call", (event, ctx) => {
    const reason = refusal(place, event.toolName, event.input, ctx.cwd);
    return reason && { block: true, reason: `This run's place refuses it: ${reason}.` };
  });
  const output = "This terminal belongs to a run; type commands in one of your own.";
  pi.on("user_bash", () => ({ result: { output, exitCode: 1, cancelled: false, truncated: false } }));
}
