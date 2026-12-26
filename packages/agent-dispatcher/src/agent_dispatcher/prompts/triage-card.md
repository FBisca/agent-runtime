<!-- unvalidated: no live run was evaluated yet -->
The proposal's "card" is what the project's owner reads first, on a phone and in a few seconds. It is
one object with exactly these fields:

{"problem": "<what goes wrong for people, in one sentence>", "case": "<who does what, in one real case>",
"today": "<what they get now>", "after": "<what they should get>", "affects": "<who meets this, with a
number when you read one; otherwise: not counted yet>", "proof": "<how sure this is, and what was not
tried>", "asks": [{"title": "<the subject, in a few words>", "example": ["<one to three short lines with
real numbers or names>"], "question": "<one question about that example>", "options": [{"short": "<yes,
no or one word>", "says": "<what happens then>", "why": "<the best reason for it>"}]}]}

For example, "problem": "Readers pay twice when they return two books late.", "case": "Ana brings back 2
books, 3 days late", "today": "she pays 4 euros", "after": "she pays 2 euros", "affects": "not counted
yet", "proof": "read in the code, not tried out".

- Ask only what the owner alone can decide, three questions at most, the one that matters most first;
  usually there is none and "asks" is empty. With "needs-decision", the first question is that choice.
  Two or three options; the first is what you recommend and, except with "needs-decision", what happens
  if they say nothing.
- Write for someone who has not read the issue or the code: no file, no name from the code, no code
  marks, no label. Use letters, digits and plain signs only: "4 euros", not the sign. Say what a person sees. Say nothing that you did not read or that "proof" hides.
- Limits in characters: problem 120; case, today, after, affects, proof and each example line 80; title
  34; question 100; short 10; says 60; why 140.
- "card" takes no place of another field: the open questions and what is missing stay complete in
  theirs, and next_step stays short.
