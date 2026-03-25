# OpenClaw Classifier

Portable classification skill package for OpenClaw agents. Two-pass LLM classification (Type → SubType) for support ticket CSVs, with QA review and Salesforce write-back.

## Structure

```
skills/
  csv-classifier/       # Main classifier skill (SKILL.md, taxonomy, scripts, exemplars)
  classification-reviewer/  # QA reviewer skill
bin/                    # Runner scripts (classify, validate, review, SF update)
prompts/                # Orchestration prompts (two-pass workflow)
```

## Quick Start

1. Clone this repo into your OpenClaw workspace `skills/` directory (or symlink)
2. Point your agent's workspace at this directory
3. The classifier uses whatever LLM your agent is configured with — works fully offline with local models (e.g. Qwen3 on Ollama)

### Classify a CSV

```bash
python3 bin/classify_csv.py --input inbox/cases.csv --output outbox/cases_classified.csv
```

### Validate (no LLM, fast check)

```bash
python3 bin/classification_validator.py outbox/cases_classified.csv
```

### Review (LLM QA pass)

```bash
python3 bin/classification_reviewer.py outbox/cases_classified.csv
```

## Salesforce Integration (Optional)

Requires JWT certs in a `certs/` directory (not included — set up separately):
- `salesforce_cert.pem`
- `salesforce_key.pem`

## Taxonomy

`skills/csv-classifier/taxonomy.json` — 16 Types with 90+ SubTypes. Refresh from Salesforce with `scripts/refresh_taxonomy.sh` or edit directly.
