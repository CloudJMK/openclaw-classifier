#!/usr/bin/env python3
"""
CSV Classifier for IXL Support Tickets.

Reads a CSV, classifies each row's Description into Type + SubType
using an OpenAI-compatible API (works with GPT, Ollama, etc.).

Modes:
  --batch-size N     Classify N rows per API call (default 10, 1 = single-row)
  --batch-api        Generate an OpenAI Batch API JSONL file instead of calling live

Usage:
  # Single-row (legacy)
  python3 classify.py --input tickets.csv --batch-size 1

  # Batched (recommended for scale)
  python3 classify.py --input tickets.csv --batch-size 10

  # Local Ollama
  python3 classify.py --input tickets.csv --base-url http://localhost:11434/v1 --model llama3.1:8b

  # Generate Batch API file (for 4M+ records via OpenAI async)
  python3 classify.py --input tickets.csv --batch-api --output batches/tickets.jsonl
"""

import argparse
import csv
import json
import os
import sys
import time
import urllib.request
import urllib.error
from pathlib import Path


SCRIPT_DIR = Path(__file__).parent
PROMPT_PATH = SCRIPT_DIR / "prompt.txt"
TAXONOMY_PATH = SCRIPT_DIR.parent / "taxonomy.json"
CHECKPOINT_PATH = Path("/tmp/classify_checkpoint.json")


def load_prompt_template():
    """Load the classification prompt template."""
    with open(PROMPT_PATH) as f:
        return f.read()


def load_taxonomy():
    """Load taxonomy for validation."""
    with open(TAXONOMY_PATH) as f:
        data = json.load(f)
    valid = {}
    for entry in data["types"]:
        valid[entry["type"]] = entry["subtypes"]
    return valid


def build_batch_prompt(prompt_template, rows, subject_col, desc_col):
    """Build a batched classification prompt for multiple rows."""
    # Extract the system instructions (everything before the last ticket block)
    # The template ends with Subject: "{subject}"\nDescription: "{description}"\nAnswer:
    # We replace that with a multi-ticket block
    base = prompt_template.split('Now classify this ticket.')[0].strip()

    ticket_lines = []
    for i, row in enumerate(rows):
        subject = row.get(subject_col, "")[:200]
        description = row.get(desc_col, "")[:500]
        ticket_lines.append(
            f'TICKET {i}:\n'
            f'Subject: "{subject}"\n'
            f'Description: "{description}"'
        )

    tickets = "\n\n".join(ticket_lines)
    return (
        f'{base}\n\n'
        f'Now classify these {len(rows)} tickets. '
        f'Respond with ONLY a JSON array of objects, one per ticket in order. '
        f'Each object must have "type" and "subtype" keys:\n\n'
        f'{tickets}\n\n'
        f'Answer:'
    )


def api_call(url, payload, api_key, timeout=60, max_retries=2):
    """Make an OpenAI-compatible chat completions call."""
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    for attempt in range(max_retries + 1):
        try:
            req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if attempt < max_retries and e.code in (429, 500, 502, 503):
                wait = 2 ** attempt
                if e.code == 429:
                    # Check for Retry-After header
                    retry_after = e.headers.get("Retry-After")
                    if retry_after:
                        wait = max(wait, int(retry_after))
                print(f"  HTTP {e.code}, retrying in {wait}s...", file=sys.stderr)
                time.sleep(wait)
                continue
            raise
        except Exception as e:
            if attempt < max_retries:
                time.sleep(1)
                continue
            raise


def parse_content(content):
    """Parse LLM response content, handling markdown wrapping."""
    content = content.strip()
    if content.startswith("```"):
        lines = content.split("\n")
        content = "\n".join(lines[1:-1] if lines[-1].strip() == "```" else lines[1:])
        content = content.strip()
    return json.loads(content)


def classify_row(subject, description, base_url, model, api_key, prompt_template):
    """Classify a single row."""
    prompt = prompt_template.replace("{subject}", subject).replace("{description}", description)
    payload = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.0,
        "max_tokens": 100,
    }).encode("utf-8")

    url = f"{base_url.rstrip('/')}/chat/completions"
    result = api_call(url, payload, api_key, timeout=30)
    content = result["choices"][0]["message"]["content"]
    parsed = parse_content(content)
    return parsed.get("type", "PARSE_ERROR"), parsed.get("subtype", "")


def classify_batch(rows, base_url, model, api_key, prompt_template, subject_col, desc_col):
    """Classify a batch of rows in one API call. Returns list of (type, subtype) tuples."""
    prompt = build_batch_prompt(prompt_template, rows, subject_col, desc_col)
    payload = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.0,
        "max_tokens": 50 * len(rows),  # ~50 tokens per row output
    }).encode("utf-8")

    url = f"{base_url.rstrip('/')}/chat/completions"
    try:
        result = api_call(url, payload, api_key, timeout=120)
        content = result["choices"][0]["message"]["content"]
        parsed = parse_content(content)

        # Handle both array and object-with-array responses
        if isinstance(parsed, dict):
            parsed = parsed.get("classifications", parsed.get("results", [parsed]))
        if not isinstance(parsed, list):
            parsed = [parsed]

        results = []
        for i in range(len(rows)):
            if i < len(parsed):
                item = parsed[i]
                results.append((
                    item.get("type", "PARSE_ERROR"),
                    item.get("subtype", "")
                ))
            else:
                results.append(("PARSE_ERROR", "missing from batch response"))
        return results

    except Exception as e:
        print(f"  Batch failed: {e}", file=sys.stderr)
        return [("API_ERROR", str(e))] * len(rows)


def validate_result(type_val, subtype_val, taxonomy):
    """Check if the classification is valid per taxonomy."""
    if type_val not in taxonomy:
        return type_val, subtype_val, False
    if subtype_val and subtype_val not in taxonomy[type_val]:
        return type_val, subtype_val, False
    if not subtype_val and not taxonomy[type_val]:
        return type_val, "", True  # Type has no subtypes, empty is correct
    return type_val, subtype_val, True


def save_checkpoint(processed, total, classifications):
    """Save progress for crash recovery."""
    with open(CHECKPOINT_PATH, "w") as f:
        json.dump({
            "processedRows": processed,
            "totalRows": total,
            "classifications": classifications,
            "updatedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }, f)


def generate_batch_api_file(rows, output_path, model, prompt_template, subject_col, desc_col, batch_size):
    """Generate an OpenAI Batch API JSONL file."""
    requests = []
    for batch_start in range(0, len(rows), batch_size):
        batch = rows[batch_start:batch_start + batch_size]
        prompt = build_batch_prompt(prompt_template, batch, subject_col, desc_col)

        requests.append({
            "custom_id": f"batch-{batch_start}-{batch_start + len(batch)}",
            "method": "POST",
            "url": "/v1/chat/completions",
            "body": {
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.0,
                "max_tokens": 50 * len(batch),
            }
        })

    with open(output_path, "w") as f:
        for req in requests:
            f.write(json.dumps(req) + "\n")

    print(f"Generated {len(requests)} batch requests for {len(rows)} rows")
    print(f"Batch API file: {output_path}")
    print(f"Submit with: openai api batches create -i {output_path} -e 24h -c batch-classify")
    return requests


def main():
    parser = argparse.ArgumentParser(description="Classify CSV support tickets into Type/SubType")
    parser.add_argument("--input", required=True, help="Input CSV file path")
    parser.add_argument("--output", help="Output CSV path (default: <input>_classified.csv)")
    parser.add_argument("--base-url", default=os.environ.get("CLASSIFY_BASE_URL", "https://api.openai.com/v1"),
                        help="OpenAI-compatible API base URL")
    parser.add_argument("--model", default=os.environ.get("CLASSIFY_MODEL", "gpt-4o-mini"),
                        help="Model name to use")
    parser.add_argument("--api-key", default=os.environ.get("OPENAI_API_KEY", ""),
                        help="API key (or set OPENAI_API_KEY)")
    parser.add_argument("--subject-col", default="Subject", help="CSV column name for subject")
    parser.add_argument("--desc-col", default="Description", help="CSV column name for description")
    parser.add_argument("--batch-size", type=int, default=10,
                        help="Rows per API call (default 10, 1 = single-row mode)")
    parser.add_argument("--batch-api", action="store_true",
                        help="Generate OpenAI Batch API JSONL file instead of calling live")
    parser.add_argument("--validate", action="store_true", default=True,
                        help="Validate results against taxonomy (default: true)")
    parser.add_argument("--no-validate", action="store_false", dest="validate")
    parser.add_argument("--dry-run", action="store_true", help="Show config without calling API")
    parser.add_argument("--resume", action="store_true",
                        help="Resume from checkpoint if available")
    args = parser.parse_args()

    input_path = Path(args.input)
    if not input_path.exists():
        print(f"Error: {args.input} not found", file=sys.stderr)
        sys.exit(1)

    prompt_template = load_prompt_template()
    taxonomy = load_taxonomy() if args.validate else None

    # Read input CSV
    with open(input_path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        fieldnames = list(reader.fieldnames)
        rows = list(reader)

    if not rows:
        print("Error: CSV is empty", file=sys.stderr)
        sys.exit(1)

    if args.subject_col not in fieldnames:
        print(f"Error: column '{args.subject_col}' not found. Columns: {fieldnames}", file=sys.stderr)
        sys.exit(1)
    if args.desc_col not in fieldnames:
        print(f"Error: column '{args.desc_col}' not found. Columns: {fieldnames}", file=sys.stderr)
        sys.exit(1)

    # Batch API file generation mode
    if args.batch_api:
        output_path = args.output or f"{input_path.stem}_batch.jsonl"
        generate_batch_api_file(rows, output_path, args.model, prompt_template,
                                args.subject_col, args.desc_col, args.batch_size)
        return

    output_path = args.output or f"{input_path.stem}_classified.csv"

    # Dry run
    if args.dry_run:
        print(f"Input: {input_path} ({len(rows)} rows)")
        print(f"Model: {args.model} @ {args.base_url}")
        print(f"Batch size: {args.batch_size}")
        print(f"Mode: {'batched' if args.batch_size > 1 else 'single-row'}")
        print(f"Columns: subject='{args.subject_col}', description='{args.desc_col}'")
        est_calls = len(rows) // args.batch_size + (1 if len(rows) % args.batch_size else 0)
        print(f"Estimated API calls: {est_calls}")
        print("\nFirst 3 rows:")
        for row in rows[:3]:
            print(f"  Subject: {row[args.subject_col][:80]}")
            print(f"  Description: {row[args.desc_col][:80]}")
            print()
        return

    # Resume from checkpoint
    classifications = {}
    start_idx = 0
    if args.resume and CHECKPOINT_PATH.exists():
        with open(CHECKPOINT_PATH) as f:
            cp = json.load(f)
        for c in cp.get("classifications", []):
            classifications[c["row"]] = c
        start_idx = cp.get("processedRows", 0)
        print(f"Resuming from checkpoint: {start_idx}/{len(rows)} rows already done")

    # Classify
    print(f"Classifying {len(rows)} rows with {args.model}...")
    print(f"API: {args.base_url}")
    print(f"Batch size: {args.batch_size}")
    print()

    valid_count = 0
    error_count = 0

    if args.batch_size <= 1:
        # Single-row mode
        for i, row in enumerate(rows):
            if i < start_idx:
                continue
            subject = row.get(args.subject_col, "")
            description = row.get(args.desc_col, "")

            try:
                type_val, subtype_val = classify_row(
                    subject, description, args.base_url, args.model, args.api_key, prompt_template
                )
            except Exception as e:
                type_val, subtype_val = "API_ERROR", str(e)

            is_valid = True
            if taxonomy:
                type_val, subtype_val, is_valid = validate_result(type_val, subtype_val, taxonomy)

            classifications[i] = {"row": i, "type": type_val, "subtype": subtype_val, "valid": is_valid}
            if is_valid:
                valid_count += 1
            else:
                error_count += 1

            status = "OK" if is_valid else "FLAG"
            print(f"  [{i+1}/{len(rows)}] {status} | {type_val} > {subtype_val} | {subject[:50]}")

            if (i + 1) % 50 == 0:
                save_checkpoint(i + 1, len(rows), list(classifications.values()))
    else:
        # Batched mode
        for batch_start in range(start_idx, len(rows), args.batch_size):
            batch = rows[batch_start:batch_start + args.batch_size]
            batch_num = batch_start // args.batch_size + 1
            total_batches = (len(rows) + args.batch_size - 1) // args.batch_size

            try:
                results = classify_batch(
                    batch, args.base_url, args.model, args.api_key,
                    prompt_template, args.subject_col, args.desc_col
                )
            except Exception as e:
                print(f"  Batch {batch_num} failed: {e}", file=sys.stderr)
                results = [("API_ERROR", str(e))] * len(batch)

            for j, (type_val, subtype_val) in enumerate(results):
                idx = batch_start + j
                is_valid = True
                if taxonomy:
                    type_val, subtype_val, is_valid = validate_result(type_val, subtype_val, taxonomy)

                classifications[idx] = {"row": idx, "type": type_val, "subtype": subtype_val, "valid": is_valid}
                if is_valid:
                    valid_count += 1
                else:
                    error_count += 1

            processed = min(batch_start + len(batch), len(rows))
            print(f"  Batch {batch_num}/{total_batches} ({processed}/{len(rows)} rows) "
                  f"| valid: {valid_count}, flagged: {error_count}")

            save_checkpoint(processed, len(rows), list(classifications.values()))

    # Apply classifications to rows
    out_fieldnames = list(fieldnames)
    for col in ["Type", "SubType__c", "Confidence", "Flag"]:
        if col not in out_fieldnames:
            out_fieldnames.append(col)

    for i, row in enumerate(rows):
        c = classifications.get(i, {})
        row["Type"] = c.get("type", "")
        row["SubType__c"] = c.get("subtype", "")
        row["Confidence"] = "high" if c.get("valid", False) else "low"
        row["Flag"] = "" if c.get("valid", False) else "invalid_taxonomy"

    # Write output
    with open(output_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=out_fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)

    # Summary
    print(f"\nDone! Output: {output_path}")
    print(f"Total: {len(rows)} | Valid: {valid_count} | Flagged: {error_count}")
    rate = round(valid_count / max(len(rows), 1) * 100, 1)
    print(f"Validation rate: {rate}%")

    # Clean up checkpoint on success
    if CHECKPOINT_PATH.exists():
        CHECKPOINT_PATH.unlink()

    # Output JSON summary for programmatic use
    summary = {
        "totalRows": len(rows),
        "valid": valid_count,
        "flagged": error_count,
        "validationRate": rate,
        "output": output_path,
        "model": args.model,
        "batchSize": args.batch_size,
    }
    print(json.dumps(summary))


if __name__ == "__main__":
    main()
