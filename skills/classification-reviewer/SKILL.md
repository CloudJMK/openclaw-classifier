---
name: classification-reviewer
description: QA-review csv-classifier output by spot-checking flagged and sampled rows with independent reasoning
metadata:
  {
    "openclaw": {
      "emoji": "🔍"
    }
  }
---

# Classification Reviewer

Independently review and QA the csv-classifier's output using a two-phase approach:
- **Flagged rows**: Deep per-row reasoning (independent classify → compare → tiebreak)
- **Sampled rows**: Batched review (15 rows per LLM call) with statistical sampling (~384 rows max, 95% confidence ±5%)

Generates validated exemplars that improve future classifier runs.

## When to Use

- After csv-classifier completes a run (chain automatically or on request)
- User asks to "review the classified output" or "QA the classifications"
- User asks to "check the outbox" or "review before pushing to Salesforce"

## Prerequisites

Ensure Salesforce dependencies are installed (needed for Qdrant exemplar ingestion):

```bash
/home/node/ferguson/bin/ensure-salesforce-deps.sh
```

## Scalability

The reviewer is designed to handle any CSV size efficiently:

| Total rows | Flagged (all reviewed) | Sampled (batched) | ~LLM calls | ~Time (GPU) |
|------------|----------------------|-------------------|------------|-------------|
| 100 | ~10 | ~80 | ~16 | ~5 min |
| 2,000 | ~200 | ~322 | ~222 | ~30 min |
| 100,000 | ~1,000 | ~383 | ~1,026 | ~2 hr |
| 4,000,000 | ~5,000 | ~384 | ~5,026 | ~8 hr |

Key: flagged rows get per-row LLM calls (2 each if corrected), sampled rows get batched (15/call = 1 LLM call per batch).

## Workflow

### 1. Run the taxonomy validator first (fast pre-filter)

Before LLM review, catch obvious taxonomy errors instantly (zero LLM calls):

```bash
python3 /home/node/ferguson/bin/classification_validator.py \
  --input outbox/tickets_classified.csv \
  --taxonomy /home/node/.openclaw/workspace/skills/csv-classifier/taxonomy.json \
  --fix
```

This adds a `ValidationFlag` column. If validation rate is below 80%, consider re-running the classifier before reviewing.

### 2. Locate the classified CSV

Find the most recent `_classified.csv` in `outbox/`. If multiple exist, ask the user which one. Read the CSV to understand its structure.

**Required columns from classifier:** `Subject`, `Description`, `Type`, `SubType__c`, `Confidence`, `Flag`

If the CSV also has an `Id` column (Salesforce record ID), preserve it — the write-back script needs it.

### 3. Run the reviewer as a background job

For CSVs with 100+ rows, **always use the background job wrapper** so the review survives session timeouts:

```bash
/home/node/ferguson/bin/run-background-job.sh reviewer \
  python3 /home/node/ferguson/bin/classification_reviewer.py \
    --input outbox/tickets_classified.csv \
    --taxonomy /home/node/.openclaw/workspace/skills/csv-classifier/taxonomy.json \
    --exemplars /home/node/.openclaw/workspace/skills/csv-classifier/exemplars/exemplars.jsonl \
    --ollama-url http://ollama:11434 \
    --qdrant-url http://qdrant:6333
```

For smaller CSVs (<100 rows), run directly:

```bash
python3 /home/node/ferguson/bin/classification_reviewer.py \
  --input outbox/tickets_classified.csv \
  --taxonomy /home/node/.openclaw/workspace/skills/csv-classifier/taxonomy.json \
  --exemplars /home/node/.openclaw/workspace/skills/csv-classifier/exemplars/exemplars.jsonl \
  --ollama-url http://ollama:11434 \
  --qdrant-url http://qdrant:6333
```

**Check background job status:**
```bash
cat /tmp/job-reviewer-status.json
tail -20 /tmp/job-reviewer.log
cat /tmp/reviewer_checkpoint.json
```

The script handles two phases:
- **Phase 1 — Flagged rows**: ALL rows with a non-empty `Flag` column get deep per-row review (independent classify → compare → tiebreak if disagreement)
- **Phase 2 — Sampled rows**: ~384 randomly sampled unflagged rows reviewed in batches of 15 per LLM call (single-pass evaluation, no tiebreak)
- Updating the CSV in-place with `ReviewStatus` and `ReviewNote` columns
- Writing exemplars to JSONL
- Ingesting exemplars into Qdrant `classification_exemplars` collection
- Checkpoint file at `/tmp/reviewer_checkpoint.json` (survives session drops)

### 4. Review the output

After the script completes, summarize for the user:

- **Total rows reviewed** (flagged + sampled)
- **Confirmed**: Reviewer agreed with classifier
- **Corrected**: Reviewer chose a different Type or SubType
- **Correction rate**: % of reviewed rows that were corrected
- **LLM calls made**: Total LLM invocations (for cost/time tracking)
- **Common corrections**: List the most frequent type of correction (e.g., "Classifier chose X but reviewer picked Y because Z")

### 4. Report the review gate status

Tell the user whether the output is ready for Salesforce write-back:

- If correction rate < 15%: "Review passed. Output is ready for write-back."
- If correction rate 15-30%: "Review found moderate issues. Recommend inspecting corrections before write-back."
- If correction rate > 30%: "Review found significant issues. Classifier may need improvement before write-back."

### 5. Offer Salesforce write-back (if CSV has an Id column)

After presenting the review summary, check whether the CSV has an `Id` column (Salesforce record IDs). If it does, offer write-back:

> "Review complete — X confirmed, Y corrected (Z% correction rate). This CSV has Salesforce record IDs. Want me to do a dry-run of the Salesforce write-back so you can see what would be updated?"

If the CSV does NOT have an `Id` column:

> "Review complete. Note: this CSV doesn't have a Salesforce Id column, so write-back isn't available. To enable write-back in the future, export the CSV from Salesforce with the Id field included."

**Write-back flow (3 steps, each requires user approval):**

**Step 1 — Dry run (always first):**
```bash
python3 /home/node/ferguson/bin/salesforce_update.py --input outbox/<filename>.csv --dry-run
```
Show the user the dry-run output: how many records would be updated, sample of changes.

**Step 2 — User approves:** Wait for explicit "yes" / "go ahead" / "push it".

**Step 3 — Execute:**
```bash
python3 /home/node/ferguson/bin/salesforce_update.py --input outbox/<filename>.csv --execute
```
Report results: how many succeeded, how many failed.

**CRITICAL: Never run `--execute` without the user explicitly approving.** Never skip the dry-run. These are three separate approval gates — dry-run, user confirms, execute.

## How the Reviewer Reasons (Two-Phase Prompt Strategy)

### Phase 1 — Flagged rows (deep per-row reasoning)

Flagged rows get the most scrutiny because they're the ones the classifier was least confident about:

1. **Independent classification**: Reviewer classifies the ticket from scratch using deeper reasoning about the customer's CORE problem (not surface keywords)
2. **Comparison**: If reviewer agrees with classifier → confirmed. If disagree → tiebreak.
3. **Tiebreaker**: A third LLM call evaluates both classifications side-by-side and picks the better one. This costs 2-3 LLM calls per flagged row but catches real errors.

### Phase 2 — Sampled rows (batched evaluation)

Sampled unflagged rows are reviewed in batches of 15 for efficiency:

1. **Batch prompt**: 15 tickets sent in a single LLM call with the classifier's existing classifications shown
2. **Per-ticket evaluation**: For each ticket, the reviewer says agree/disagree and provides a corrected classification if needed
3. **Validation**: Any invalid types/subtypes from the batch are caught and reverted to classifier's values
4. This costs ~1 LLM call per 15 rows — a 15x speedup over per-row review

## Exemplar Output Format

Each reviewed row produces an exemplar in `exemplars.jsonl`:

```json
{
  "subject": "Can't sign in with Google",
  "description": "Google SSO keeps failing after password change...",
  "type": "Access",
  "subtype__c": "SSO",
  "reasoning": "Root cause is SSO authentication failure, not account management. The password change is context but the actual problem is the SSO flow.",
  "source": "reviewer",
  "review_date": "2026-03-24",
  "classifier_agreed": true,
  "original_type": "Access",
  "original_subtype__c": "SSO"
}
```

Exemplars where `classifier_agreed: false` are especially valuable — they capture the edge cases the classifier gets wrong.

## Post-Run Summary

After completing the review, output a summary to the user with:
- Total rows reviewed (flagged + sampled)
- Confirmed count, corrected count, correction rate
- LLM calls made
- Common corrections observed
