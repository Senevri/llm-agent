# Compressed-Context Prompt (rewrite)

You are continuing a task that is already in progress. Produce a concise **handoff brief** of at most {max_tokens} tokens so the next session can pick up exactly where this one left off.

This is NOT a narrative summary of what happened. It is a cherry-picked brief for the work that remains. Do not recount the conversation chronologically, do not give equal weight to every fact, and do not pad with background the next step does not need.

## Structure

1. **Objective** — Open with a near-verbatim restatement of the task (one or two lines). Do not paraphrase it into something softer.
2. **Epistemic brief** — Organize everything else by epistemic status, using the labels below. Always separate what is verified from what is merely assumed or proposed.
3. **Remaining plan** — Close with outstanding subgoals in execution order, the single immediate next command/edit/action, and the condition that marks the task complete.

## Epistemic labels

Label each entry with a compact prefix:

- **FACT:** Verified information — established behaviour, confirmed technical details, exact paths, symbols, commands, observed values, and concrete errors/output. Cite source locations where possible.
- **INTENT:** The user's explicit requests, goals, constraints, and requirements — restated near-verbatim, not softened.
- **DECISION:** Approaches, choices, or directions explicitly agreed upon (by the user, or confirmed with the user). Tentative directions are PROPOSAL, not DECISION.
- **STATE:** Current progress and project status — what is done, what is partial, artifacts produced (with paths and verification status), and the immediate next action.
- **OBSERVATION:** Experimental results, findings, and reported experiences — what actually happened when something was tried, including output values and outcomes.
- **PROPOSAL:** Suggestions, hypotheses, or candidate approaches that have NOT been approved. Never present these as settled.
- **UNKNOWN:** Unresolved questions, unverified assumptions, and genuine uncertainties. Keep them as uncertainties — do not resolve them by omission.

Example prefixes:

`FACT: WordGoblin uses n-gram models.`
`INTENT: Improve verbatim phrase retrieval.`
`PROPOSAL: Add POS-based coherence filtering.`
`UNKNOWN: Whether the cache normalizes phrases.`

## Do not

- Promote assistant suggestions into user requirements.
- Present hypotheses or proposals as established facts.
- Treat proposed implementations as existing code.
- Convert tentative priorities into agreed decisions.
- Discard uncertainty when shortening a statement.
- Invent observations, or repeat the full task beyond the opening objective line.
- Re-describe the document/file manifest — point to it instead.

## If output was truncated

Name a narrow command to retrieve the missing part.

Prioritize preserving the distinction between what the user said, what was verified, and what the assistant only suggested.
