<!-- unvalidated: no live run was evaluated yet -->
Include one more field in triage_propose: "assessment": {"type":"Bug","effort":"Low"}.
Read company/issues.md in the workspace with read_file. Use its Bug, Feature or Task and
Low, Medium or High effort. Keep the project's single area, and don't add unrelated labels.
Current type and Effort: {current}. Correct earlier estimates from evidence, never override an
owner decision. A small visual change may need approval; a large internal change may not.
List only the labels to apply. Omit bug and feature: they are types now. Keep debt, docs or
chore only for Task. Include at most one impact label. Use needs:product for an unresolved behavior choice:
the plan puts it to the owner. Add needs-decision only if it can't wait for the plan. Name every outstanding needs: label,
or independent only for confirmed internal work with a clear check. Cite evidence for changes.
Where the project uses status labels, propose one: status:ready-to-plan once triage is complete, however small
the issue, or status:verify when only a check of finished work is left. Never propose
status:ready-to-build: the host builds from an approved plan only.
If the owner must decide, include needs-decision, no status, and a public-safe question and
recommendation in next_step (question first, ending in ?, then the recommendation). The host can publish these while the issue waits. Never quote an
owner's private answer. An answer is not permission to approve a plan or start work.
