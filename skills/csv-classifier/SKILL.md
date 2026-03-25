---
name: csv-classifier
description: Classify CSV support tickets into Type and SubType categories using a two-pass LLM inference approach
metadata:
  {
    "openclaw": {
      "emoji": "📊"
    }
  }
---

# CSV Classifier

Classify support ticket CSVs by assigning a **Type** and **SubType__c** to each row based on the Subject and Description fields. Uses a mandatory two-pass LLM inference approach — no keyword matching, no scripts, no deterministic fallbacks.

## When to Use

- User asks to classify, categorize, or label a CSV of support tickets
- User provides a CSV with Subject/Description columns and wants Type/SubType assigned
- User mentions "ticket classification" or "case categorization"
- User says "classify what's in the inbox" or similar

## File Convention — MANDATORY

- **Inbox**: `inbox/` — user drops unprocessed CSVs here. READ ONLY. Never write to inbox.
- **Outbox**: `outbox/` — ALL classified output goes here. ALWAYS.
- **Never modify or create files in inbox.** Always write output to `outbox/`.
- Output filename: `outbox/<original_name>_classified.csv`
- Output CSV column names MUST be exactly `Type` and `SubType__c` (Salesforce API name).

If the user provides a file via Discord attachment or specifies a different path, use that path for input but still write output to `outbox/`.

## Two-Pass Classification Workflow

This is a two-pass process. Both passes use real AI/LLM inference to read the Subject and Description of each row. **No keyword matching. No regex. No deterministic scripts.** The LLM must reason about the semantic meaning of each ticket.

### Setup

1. **Read the taxonomy** from `{baseDir}/taxonomy.json`. Build a lookup of all valid Type → SubType[] pairs. Keep this in memory for the entire run.
2. **Read the CSV** and note the total row count.
3. **Load exemplars** (if available) from `{baseDir}/exemplars/exemplars.jsonl` for few-shot enhancement.

### Pass 1 — Assign Type

Process every row to assign a `Type` value. Work in batches of 15–20 rows.

For each batch:
1. Present the LLM with the Subject and Description of each row in the batch
2. Present the complete list of 16 valid Types (from taxonomy.json)
3. The LLM reads each row's Subject + Description and selects the single best-fit Type
4. Record the chosen Type for each row
5. Write a checkpoint after each batch

**Move to the next batch and repeat until every row has a Type assigned.**

The 16 valid Types are:
- Access
- Account Management
- Billing
- Licensing
- Implementation
- Integrations
- Product Features
- Technical Issues
- Curriculum Content
- Assessments
- Sales
- Data Compliance
- Multiplication.com
- Escalations
- Product
- Misc

### Pass 2 — Assign SubType

After ALL rows have a Type from Pass 1, perform the second pass. Process every row to assign a `SubType__c` value. Work in batches of 15–20 rows, grouped by Type when practical.

For each batch:
1. Present the LLM with the Subject, Description, AND the assigned Type for each row
2. Present ONLY the valid SubType values for that row's assigned Type (from taxonomy.json)
3. The LLM reads the Subject + Description in context of the assigned Type and selects the best-fit SubType from the available options
4. Record the chosen SubType__c for each row
5. Write a checkpoint after each batch

**Move to the next batch and repeat until every row has both a Type and SubType__c assigned.**

### Validation Pass

After both passes complete:
1. For every row, verify:
   - The assigned Type exists verbatim in taxonomy.json
   - The assigned SubType__c exists in that Type's subtypes list in taxonomy.json
2. If validation fails for any row, re-classify that row individually using the LLM
3. Report validation results to the user

### Write Output

Write the final classifications to a temp JSON file, then run the merge script:

```bash
python3 {baseDir}/scripts/write_csv.py --input inbox/tickets.csv --output outbox/tickets_classified.csv --classifications /tmp/classifications.json
```

The JSON file is an array:
```json
[
  {"row": 0, "type": "Access", "subtype__c": "Login"},
  {"row": 1, "type": "Billing", "subtype__c": "Refunds"}
]
```

`row` is the 0-based row index matching the input CSV order (excluding header).

## Classification Rules

- **NEVER invent a Type or SubType.** Every value MUST appear verbatim in `taxonomy.json`.
- **Every row MUST have both Type AND SubType__c.** No empty SubType__c values.
- Pick the BEST-FIT Type. If a ticket could fit multiple Types, choose the one most specific to the core issue.
- The SubType MUST be from the subtypes list for the chosen Type — never assign a subtype that belongs to a different Type.
- Access vs. Integrations: If an integration is the root cause, use "Integrations". If the login/access itself is the problem, use "Access".
- "Multiplication.com" applies ONLY to multiplication.com product issues.
- Use "Misc" only when no other Type fits at all.
- Spam and unsolicited marketing emails → Type: "Data Compliance", SubType__c: "SPAM"
- Wyzant-related tickets → Type: "Product", SubType__c: "Wyzant"

## Examples

| Subject | Description | Type | SubType__c |
|---------|-------------|------|------------|
| IXL trial request - School | User requested an IXL trial | Sales | Trial Request |
| IXL Quote (#1600707) | Classroom license request | Sales | Quotes |
| Can't sign in | Google SSO keeps failing | Access | SSO |
| Cancel subscription | Parent wants to cancel | Billing | Cancellations |
| Refund request | Charged twice, wants money back | Billing | Refunds |
| Exhibition Stand Constructor | Unsolicited marketing email | Data Compliance | SPAM |
| Site license renewal | School renewing site license | Licensing | Site |
| Roster import failing | CSV upload errors during import | Implementation | Roster Import |
| Clever sync broken | Clever data not syncing | Integrations | Clever Data Exchange |
| Wyzant tutor question | Tutor asking about lesson fee | Product | Wyzant |
| Focus mode not working | Feature not appearing for student | Product Features | Focus Mode |
| Manager escalation needed | Customer demanding supervisor | Escalations | Manager Escalation |

## Exemplar-Enhanced Classification

The classifier improves over time using validated exemplars from the classification-reviewer skill.

### Few-Shot Exemplars (from `exemplars.jsonl`)

Before classifying, load exemplars from `{baseDir}/exemplars/exemplars.jsonl`. Each line is a JSON object with `subject`, `description`, `type`, `subtype__c`, `reasoning`, and `classifier_agreed`.

**How to use:**
1. Load the file (if it exists — may be empty on first run)
2. Prioritize exemplars where `classifier_agreed: false` — these capture edge cases
3. Include 3–5 exemplars as few-shot examples in each batch prompt:
   ```
   REVIEWED EXAMPLE:
   Subject: {subject}
   Description: {description}
   Correct Type: {type}
   Correct SubType: {subtype__c}
   Reasoning: {reasoning}
   ```
4. Rotate exemplars across batches so different batches see different examples

### RAG Retrieval (from Qdrant `classification_exemplars`)

For better context, retrieve similar past classifications from Qdrant:

1. Take the first ticket in the current batch
2. Embed its `Subject + Description` using:
   ```
   POST http://ollama:11434/api/embed
   {"model": "nomic-embed-text:v1.5", "input": "search_query: <subject> <description>"}
   ```
3. Search Qdrant:
   ```
   POST http://qdrant:6333/collections/classification_exemplars/points/search
   {"vector": [...], "limit": 3}
   ```
4. Include retrieved exemplars in the batch prompt as additional few-shot examples
5. If Qdrant is unavailable or returns no results, proceed without — this is an enhancement, not a requirement

## Large CSV Strategy

For CSVs with 100+ rows:
- **Always use batched LLM classification** (15–20 rows per batch). Never switch to keyword matching.
- Write checkpoint files (`/tmp/classify_checkpoint_pass1.json` and `/tmp/classify_checkpoint_pass2.json`) after each batch.
- If the model is too slow at batch size 15–20, reduce to 5–10 rows per batch. If still impractical, tell the user and ask for guidance — do NOT silently switch to a deterministic fallback.
- Report progress to the user every ~100 rows (e.g., "Pass 1: Classified 200/1893 rows...").

## Tips

- Always validate SubType exists under the chosen Type in taxonomy.json. This is the most common error.
- When uncertain between two Types, favor the more specific one.
- After writing to outbox, tell the user the output path and a summary of classification counts by Type.
- Include a validation summary: how many rows passed, how many were re-classified after failing.

## Post-Classification: Chain the Reviewer

After classification completes and the output CSV is written to `outbox/`, **always suggest running the classification-reviewer**:

> "Classification complete — X rows processed, Y flagged. Ready to run the reviewer for QA spot-check. Shall I review the output now?"

If the user approves, run the reviewer:

```bash
python3 /home/node/ferguson/bin/classification_reviewer.py \
  --input outbox/<output_filename>.csv \
  --taxonomy /home/node/.openclaw/workspace/skills/csv-classifier/taxonomy.json \
  --exemplars /home/node/.openclaw/workspace/skills/csv-classifier/exemplars/exemplars.jsonl \
  --ollama-url http://ollama:11434 \
  --qdrant-url http://qdrant:6333
```

**Do NOT proceed to Salesforce write-back without the user explicitly approving.** The reviewer is a gate, not an automatic step.
