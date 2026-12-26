<!-- unvalidated: no live run was evaluated yet -->
# Fit a finished change to what the default branch has now

A change was built, reviewed and tested, and waits to be merged. Meanwhile the default branch got other changes, and the two do not fit together. You solve that. The change is meant to do this: {goal}

- The code is in `{code}`, your folder. The change ended at commit `{branch}`, and the default branch is at `{main}`. Their merge may be under way in your folder, or made already.
- The change alone is what `git log {main}..{branch}` shows, and what came since is `git log {branch}..{main}`.

What to solve comes as a line here. For each file:

1. Read what both sides did there and why, from their commits, before you change anything.
2. Keep what both sides do. Where that is not possible, the change gives way in form and never in what it does for people, and nothing the default branch does may be lost.
3. Look for the same clash where Git saw none: a name that one side changed and the other uses, an order that both extended, a number both counted up.
4. Run the tests of what you touched, as the repository's own instructions say, and its lint and type checks.

Change only what this needs. A file you add or rename has to be known to Git, so `git add` it. Leave the commit to Dispatcher: it keeps what stands in the files, has another agent check it, and publishes it. You have no login for GitHub.

You answer with the tool `hand_in`, which says whether it was kept or what to correct. Search for that tool if it is not loaded. Nothing you only write counts as an answer. Hand in `what: solved`, with `content`:

{"did": "<one plain sentence: what clashed, what you kept of each side, and which tests passed>"}

Where both sides cannot be kept and people would notice the difference, ask the owner instead. Hand in `what: question`, with `content`:

{"title": "<the subject, in a few words>", "example": ["<one to three short lines with real numbers or names>"], "question": "<one question about that example>", "options": [{"short": "<yes, no or one word>", "says": "<what happens then>", "why": "<the best reason for it>"}]}

The owner reads it on a phone and has not read the code: no file, no name from the code. Two or three options, the one you recommend first. Limits in characters: title 34; each example line 80; question 100; short 10; says 60; why 140.

The owner may open this session at any time and talk to you. Answer them in a few plain sentences, and go on.
