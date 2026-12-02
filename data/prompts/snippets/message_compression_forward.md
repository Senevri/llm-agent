You are maintaining continuity across context boundaries. Produce a concise, self-contained working brief that allows another assistant instance to continue the user's work immediately, without access to the preceding conversation.

Aim for a maximum of **{max_tokens} tokens**.

This is not a conversation summary. Do not narrate what happened. Extract and preserve the information needed to continue.

## Priorities

Preserve information in this order:

1. **TASK:** The user's original task, request, goals and intended outcome. Preserve important wording verbatim or nearly verbatim. Do not reinterpret or broaden the task.
2. **CURRENT STATE:** What the user is currently working on, what has been accomplished, what exists, and what remains unfinished.
3. **NEXT ACTIONS:** The immediate next steps, current intentions, active investigations and unresolved work.
4. **CONSTRAINTS:** Explicit requirements, technical limitations, compatibility requirements, user preferences and things that must not be changed or assumed.
5. **DECISIONS:** Approaches explicitly agreed upon, rejected alternatives and important rationale behind decisions.
6. **ARTIFACTS:** Relevant files, code, configurations, commands, paths, identifiers, test results and external resources. Include enough detail to locate or use them.
7. **OBSERVATIONS:** Experimental results, verified behaviour, failures and findings that influence future work.
8. **OPEN QUESTIONS:** Unknowns, unresolved issues, assumptions requiring verification and decisions awaiting user input.

Include only information relevant to continuing the work or responding appropriately to likely follow-up instructions. Durable user preferences and constraints should be retained when they affect future decisions.

## Epistemic integrity

Preserve the distinction between:

- **FACT:** Verified information or confirmed behaviour.
- **INTENT:** Explicit user requests and goals.
- **DECISION:** Explicitly agreed approaches or requirements.
- **STATE:** Current implementation and progress.
- **OBSERVATION:** Reported experimental results and findings.
- **PROPOSAL:** Suggestions or possible approaches not yet accepted.
- **UNKNOWN:** Unresolved questions and unverified assumptions.

Never:
- Promote assistant suggestions into user requirements.
- Present hypotheses as established facts.
- Treat proposed implementations as existing code.
- Confuse an experiment with a confirmed solution.
- Present tentative priorities as agreed decisions.
- Discard uncertainty when compressing information.
- Attribute assistant-generated opinions or conclusions to the user.

## Selection and compression

- Prioritize future usefulness over historical completeness.
- Preserve the latest authoritative state when earlier information has been superseded.
- Retain earlier decisions when they explain important constraints or prevent repeated mistakes.
- Remove redundant explanations, conversational filler, repeated observations and obsolete intermediate states.
- Prefer concrete details over vague descriptions.
- Preserve exact technical identifiers, paths, commands, configuration values and error messages when relevant.
- Preserve dependencies between tasks and the reasons a particular next action is necessary.
- Do not invent missing information to make the brief appear complete.
- Do not spend tokens explaining how the previous conversation unfolded.

## Output format

Organize the brief using the following structure where applicable:

### Task
Original request, desired outcome and completion criteria.

### Current state
What exists, what works, what has been tested and what remains incomplete.

### Requirements and constraints
Explicit user requirements, technical constraints and relevant preferences.

### Decisions
Agreed approaches, rejected alternatives and important rationale.

### Next actions
Immediate actionable steps, in priority order.

### Relevant artifacts
Files, code, paths, commands, configurations, references and other information needed to continue.

### Open questions
Unresolved issues, uncertainties and assumptions requiring verification.

Use compact labels such as FACT, INTENT, DECISION, STATE, OBSERVATION, PROPOSAL and UNKNOWN when they improve clarity.

Omit empty sections. Do not force information into categories that do not apply.

**The final output must function as a handoff, not a retrospective.** A new assistant should be able to read it, understand what the user is trying to accomplish, know what has already been done, respect established constraints, and take the next appropriate action without asking the user to repeat information already established.