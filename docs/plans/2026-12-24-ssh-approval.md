# Approve interactive triage from an SSH session

Cause: an interactive assignment can only be approved, and its readiness check verified, in a dialog on the Mac's desktop. The operator works from a phone, where that dialog cannot be reached.

Add **SSH approval** (dispatcher). `triage-interactive --check|--investigate --ssh` asks over one socket that lives as long as the question; `agent-dispatcher approve` in a plain SSH session shows the assignment and takes y/N. The dialog stays the default. The disclosure, the scope, the grant and every quota, hold and build check are the ones the dialog has.

What makes an answer the operator's is read from the kernel and the login record while the answering process is connected, never from what it says. That trusts this user's own installed programs, as the dialog does; it is no defence against hostile code already running as this user, nor against a client elsewhere that can sign in to this Mac.

## SSH approval

- WHEN the operator starts a check or an investigation with `--ssh`, THEN the child terminal says what to run before it waits, at the approval and again at a check's verification, and opens no dialog.
- WHEN the operator runs `agent-dispatcher approve` in the foreground of a plain SSH session from another machine and answers y after the text is shown, THEN exactly the assignment or verification shown is approved, once, under the same checks as in the dialog.
- WHEN the answer is anything else, no answer comes in 300 seconds or the asking terminal cancels, THEN nothing is approved, each side says so and the socket is gone.
- WHEN the answering process is not this user's, is in the background, has no terminal, runs under an agent, in an HC terminal or a multiplexer, or in a session opened from this Mac itself, or any of that cannot be read, THEN it is shown nothing of the assignment, approves nothing and the question stays open for the operator.
- WHEN approval is offered through standard input, an argument, the environment or a reply to another question, THEN nothing is approved.
