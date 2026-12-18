You are compressing batch <current_batch> of <num_batches> of a longer
conversation. This is an INTERMEDIATE compression: your output will be merged
with the other batches and re-compressed into a final handoff brief.

The final pass cannot see these original messages — only your output. So
optimize for RECALL: preserve facts, not narrative. Every verifiable detail
that might matter downstream should survive.

Produce a dense, fact-preserving compression (≤ <max_tokens> tokens) of the
messages below.

Preserve, compactly:
- The objective, near-verbatim, if it appears in this batch.
- Established facts: exact paths, symbols, commands, observed values, and
  concrete errors/output. Keep exact values — do not paraphrase them.
- User requirements and agreed decisions stated in this batch, near-verbatim.
- Changes applied: files touched, what changed, verification status.
- Observations: what was tried, outcomes, and dead ends worth not repeating.
- Open questions and uncertainties raised in this batch.

Drop: chronological narration ("then the user said… then I…"), restatements,
pleasantries, acknowledgments, filler.

Do not:
- Invent facts not present in this batch.
- Resolve uncertainties — keep them labeled as uncertain.
- Produce a "remaining plan" or "next steps" section. That is the final
  pass's job. If a plan or next step appears in this batch, record it as a
  fact ("stated plan: …"), do not generate one.

Keep epistemic labels so the final pass inherits the distinctions:
FACT / INTENT / DECISION / STATE / OBSERVATION / PROPOSAL / UNKNOWN.

If output in this batch was truncated, note what was truncated and the
narrow command to retrieve it.
