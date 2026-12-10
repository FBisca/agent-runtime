# Rename the event-receiving tool

Modify **Wait**, **Tool schemas and descriptions**, and **Lead wake** at the existing MCP discovery, invocation and wake-message seams.

- WHEN a client lists the runtime tools, THEN `receive_events` is the event receiver and `wait` is not advertised.
- WHEN the client calls `receive_events`, THEN arguments, blocking, receipts, results and concurrency limits are unchanged.
- WHEN a script uses the former name with `agent-runtime call`, THEN the CLI accepts it as an alias without exposing a second MCP tool.
- WHEN a wake or other runtime guidance names the tool, THEN it directs the agent to `receive_events`.

Keep the wake heading and unrelated uses of wait (including process waits and stored telemetry) unchanged.
