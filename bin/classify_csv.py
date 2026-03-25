#!/usr/bin/env python3
"""
Two-Pass CSV Classifier for IXL Support Tickets.

Reads a CSV with Subject/Description columns, classifies each row into
Type + SubType__c using a two-pass LLM approach via Ollama.

Pass 1: Assign Type (batched, 15-20 rows per call)
Pass 2: Assign SubType__c using only valid subtypes for the assigned Type

Usage:
  python3 classify_csv.py --input inbox/tickets.csv
  python3 classify_csv.py --input inbox/tickets.csv --output outbox/tickets_classified.csv
  python3 classify_csv.py --input inbox/tickets.csv --batch-size 10
  python3 classify_csv.py --input inbox/tickets.csv --ollama-url http://ollama:11434 --model llama3.1:8b
"""

import argparse
import csv
import json
import sys
import time
import urllib.request
import urllib.error
from pathlib import Path

SCRIPT_DIR = Path(__file__).parent
TAXONOMY_PATH = Path('/home/node/.openclaw/workspace/skills/csv-classifier/taxonomy.json')
CHECKPOINT_DIR = Path('/tmp')

# ---------------------------------------------------------------------------
# Taxonomy
# ---------------------------------------------------------------------------

def load_taxonomy(path):
    """Load taxonomy and build type->subtypes lookup."""
    with open(path, encoding='utf-8') as f:
        data = json.load(f)
    types = {}
    for entry in data['types']:
        types[entry['type']] = entry.get('subtypes', [])
    return types


# ---------------------------------------------------------------------------
# Ollama helpers
# ---------------------------------------------------------------------------

def ollama_call(url, model, prompt, json_mode=True, timeout=240, max_retries=2):
    """Call Ollama /api/generate and return the response text."""
    payload = {
        'model': model,
        'prompt': prompt,
        'stream': False,
        'options': {'temperature': 0},
    }
    if json_mode:
        payload['format'] = 'json'

    data = json.dumps(payload).encode('utf-8')

    for attempt in range(max_retries + 1):
        try:
            req = urllib.request.Request(
                f'{url.rstrip("/")}/api/generate',
                data=data,
                headers={'Content-Type': 'application/json'},
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                result = json.loads(resp.read().decode('utf-8'))
                return result.get('response', '').strip()
        except (urllib.error.HTTPError, urllib.error.URLError) as e:
            if attempt < max_retries:
                wait = 2 ** (attempt + 1)
                print(f'  Ollama error ({e}), retrying in {wait}s...', file=sys.stderr)
                time.sleep(wait)
                continue
            raise
        except Exception as e:
            if attempt < max_retries:
                time.sleep(2)
                continue
            raise


def parse_json_response(text):
    """Parse JSON from LLM response, handling markdown fences."""
    text = text.strip()
    if text.startswith('```'):
        lines = text.split('\n')
        text = '\n'.join(lines[1:-1] if lines[-1].strip() == '```' else lines[1:])
        text = text.strip()
    return json.loads(text)


# ---------------------------------------------------------------------------
# Pass 1: Assign Type
# ---------------------------------------------------------------------------

def build_type_prompt(type_names, batch_rows):
    """Build a prompt for Pass 1 — assign Type to a batch of rows."""
    type_list = '\n'.join(f'- {t}' for t in type_names)

    ticket_block = []
    for i, (subject, description) in enumerate(batch_rows):
        ticket_block.append(
            f'TICKET {i}:\n'
            f'Subject: {subject[:200]}\n'
            f'Description: {description[:500]}'
        )

    return (
        'You are a support ticket classifier. Read each ticket\'s Subject and Description, '
        'then assign exactly ONE Type from the valid list below.\n\n'
        'Think about the CORE issue the customer is experiencing — not surface keywords.\n\n'
        f'VALID TYPES:\n{type_list}\n\n'
        'Rules:\n'
        '- Use EXACT spelling from the list. Do not invent types.\n'
        '- If unsure, pick the most specific type that fits the core issue.\n'
        '- Use "Misc" only when nothing else fits.\n'
        '- Spam/marketing emails → "Data Compliance"\n'
        '- Wyzant tickets → "Product"\n'
        '- Multiplication.com tickets → "Multiplication.com"\n\n'
        f'Classify these {len(batch_rows)} tickets. '
        'Return a JSON array of objects in order, each with a "type" key:\n'
        '[{"type": "..."}, {"type": "..."}, ...]\n\n'
        f'{chr(10).join(ticket_block)}\n\n'
        'Answer:'
    )


def run_pass1(rows, type_names, ollama_url, model, batch_size, checkpoint_path):
    """Pass 1: Assign Type to every row. Returns list of type strings."""
    total = len(rows)
    types = [''] * total

    # Load checkpoint
    cp = {'next_index': 0, 'types': []}
    if checkpoint_path.exists():
        try:
            cp = json.loads(checkpoint_path.read_text())
            types[:len(cp['types'])] = cp['types']
        except Exception:
            pass

    start = cp['next_index']
    if start >= total:
        print(f'Pass 1: Already complete ({total} rows)', file=sys.stderr)
        return types

    print(f'Pass 1: Assigning Type — {total} rows, batch size {batch_size}, starting at row {start}', file=sys.stderr)

    for batch_start in range(start, total, batch_size):
        batch_end = min(batch_start + batch_size, total)
        batch_rows = [
            (rows[i].get('Subject', ''), rows[i].get('Description', ''))
            for i in range(batch_start, batch_end)
        ]

        prompt = build_type_prompt(type_names, batch_rows)
        try:
            response = ollama_call(ollama_url, model, prompt)
            parsed = parse_json_response(response)

            if isinstance(parsed, list):
                for j, item in enumerate(parsed):
                    idx = batch_start + j
                    if idx < total:
                        chosen = item.get('type', '')
                        if chosen in type_names:
                            types[idx] = chosen
                        else:
                            types[idx] = ''  # Will be retried
        except Exception as e:
            print(f'  Pass 1 batch error at row {batch_start}: {e}', file=sys.stderr)

        # Retry any empty types from this batch individually
        for i in range(batch_start, batch_end):
            if not types[i]:
                types[i] = retry_single_type(
                    rows[i].get('Subject', ''),
                    rows[i].get('Description', ''),
                    type_names, ollama_url, model,
                )

        # Checkpoint
        cp['next_index'] = batch_end
        cp['types'] = types[:batch_end]
        checkpoint_path.write_text(json.dumps(cp))

        done = batch_end
        if done % 100 < batch_size or done == total:
            print(f'  Pass 1: {done}/{total} rows typed', file=sys.stderr)

    return types


def retry_single_type(subject, description, type_names, ollama_url, model):
    """Retry a single row for Type classification."""
    prompt = (
        'Classify this support ticket into exactly one Type.\n'
        'Valid types: ' + json.dumps(type_names) + '\n\n'
        f'Subject: {subject[:200]}\n'
        f'Description: {description[:500]}\n\n'
        'Return JSON: {"type": "..."}\n'
        'Answer:'
    )
    try:
        response = ollama_call(ollama_url, model, prompt)
        parsed = parse_json_response(response)
        chosen = parsed.get('type', '')
        if chosen in type_names:
            return chosen
    except Exception:
        pass
    return 'Misc'


# ---------------------------------------------------------------------------
# Pass 2: Assign SubType__c
# ---------------------------------------------------------------------------

def build_subtype_prompt(chosen_type, valid_subtypes, batch_rows):
    """Build a prompt for Pass 2 — assign SubType for rows sharing a Type."""
    subtype_list = '\n'.join(f'- {s}' for s in valid_subtypes)

    ticket_block = []
    for i, (subject, description) in enumerate(batch_rows):
        ticket_block.append(
            f'TICKET {i}:\n'
            f'Subject: {subject[:200]}\n'
            f'Description: {description[:500]}'
        )

    return (
        f'These tickets have been classified as Type: "{chosen_type}".\n'
        'Now assign each ticket exactly ONE SubType from the valid list below.\n\n'
        f'VALID SUBTYPES for "{chosen_type}":\n{subtype_list}\n\n'
        'Rules:\n'
        '- Use EXACT spelling from the list. Do not invent subtypes.\n'
        '- Pick the subtype that best matches the core issue described.\n\n'
        f'Classify these {len(batch_rows)} tickets. '
        'Return a JSON array of objects in order, each with a "subtype" key:\n'
        '[{"subtype": "..."}, {"subtype": "..."}, ...]\n\n'
        f'{chr(10).join(ticket_block)}\n\n'
        'Answer:'
    )


def run_pass2(rows, types, taxonomy, ollama_url, model, batch_size, checkpoint_path):
    """Pass 2: Assign SubType__c to every row. Returns list of subtype strings."""
    total = len(rows)
    subtypes = [''] * total

    # Load checkpoint
    cp = {'next_index': 0, 'subtypes': []}
    if checkpoint_path.exists():
        try:
            cp = json.loads(checkpoint_path.read_text())
            subtypes[:len(cp['subtypes'])] = cp['subtypes']
        except Exception:
            pass

    start = cp['next_index']
    if start >= total:
        print(f'Pass 2: Already complete ({total} rows)', file=sys.stderr)
        return subtypes

    print(f'Pass 2: Assigning SubType__c — {total} rows, batch size {batch_size}, starting at row {start}', file=sys.stderr)

    # Group remaining rows by type for more efficient batching
    # But process in order to maintain checkpoint correctness
    for batch_start in range(start, total, batch_size):
        batch_end = min(batch_start + batch_size, total)
        batch_indices = list(range(batch_start, batch_end))

        # Group this batch by type
        by_type = {}
        for idx in batch_indices:
            t = types[idx]
            if t not in by_type:
                by_type[t] = []
            by_type[t].append(idx)

        for chosen_type, indices in by_type.items():
            valid_subtypes = taxonomy.get(chosen_type, [])
            if not valid_subtypes:
                # Type has no subtypes — leave empty
                for idx in indices:
                    subtypes[idx] = ''
                continue

            batch_rows = [
                (rows[idx].get('Subject', ''), rows[idx].get('Description', ''))
                for idx in indices
            ]

            prompt = build_subtype_prompt(chosen_type, valid_subtypes, batch_rows)
            try:
                response = ollama_call(ollama_url, model, prompt)
                parsed = parse_json_response(response)

                if isinstance(parsed, list):
                    for j, item in enumerate(parsed):
                        if j < len(indices):
                            chosen = item.get('subtype', '')
                            if chosen in valid_subtypes:
                                subtypes[indices[j]] = chosen
                            else:
                                subtypes[indices[j]] = ''  # Will be retried
            except Exception as e:
                print(f'  Pass 2 batch error for type "{chosen_type}": {e}', file=sys.stderr)

            # Retry any empty subtypes individually
            for j, idx in enumerate(indices):
                if not subtypes[idx] and valid_subtypes:
                    subtypes[idx] = retry_single_subtype(
                        rows[idx].get('Subject', ''),
                        rows[idx].get('Description', ''),
                        chosen_type, valid_subtypes, ollama_url, model,
                    )

        # Checkpoint
        cp['next_index'] = batch_end
        cp['subtypes'] = subtypes[:batch_end]
        checkpoint_path.write_text(json.dumps(cp))

        done = batch_end
        if done % 100 < batch_size or done == total:
            print(f'  Pass 2: {done}/{total} rows subtyped', file=sys.stderr)

    return subtypes


def retry_single_subtype(subject, description, chosen_type, valid_subtypes, ollama_url, model):
    """Retry a single row for SubType classification."""
    prompt = (
        f'This ticket is Type: "{chosen_type}". Assign exactly one SubType.\n'
        'Valid subtypes: ' + json.dumps(valid_subtypes) + '\n\n'
        f'Subject: {subject[:200]}\n'
        f'Description: {description[:500]}\n\n'
        'Return JSON: {"subtype": "..."}\n'
        'Answer:'
    )
    try:
        response = ollama_call(ollama_url, model, prompt)
        parsed = parse_json_response(response)
        chosen = parsed.get('subtype', '')
        if chosen in valid_subtypes:
            return chosen
    except Exception:
        pass
    return valid_subtypes[0] if valid_subtypes else ''


# ---------------------------------------------------------------------------
# Validation & output
# ---------------------------------------------------------------------------

def validate_and_flag(types, subtypes, taxonomy):
    """Validate all classifications. Returns flags list and stats."""
    flags = []
    invalid_count = 0
    for i in range(len(types)):
        t = types[i]
        s = subtypes[i]
        flag = ''

        if t not in taxonomy:
            types[i] = 'Misc'
            subtypes[i] = 'Incomplete'
            flag = 'invalid-type'
            invalid_count += 1
        elif s and s not in taxonomy[t]:
            subtypes[i] = 'Incomplete' if 'Incomplete' in taxonomy.get(t, []) else (taxonomy[t][0] if taxonomy[t] else '')
            flag = 'invalid-subtype'
            invalid_count += 1
        elif not s and taxonomy.get(t, []):
            # Type has subtypes but none assigned — flag it
            flag = 'missing-subtype'

        flags.append(flag)

    return flags, invalid_count


def write_output(input_path, output_path, rows, types, subtypes, flags):
    """Write classified CSV to output path."""
    # Determine fieldnames: original + Type, SubType__c, Confidence, Flag
    if rows:
        original_fields = list(rows[0].keys())
    else:
        original_fields = []

    # Remove any pre-existing classification columns
    for col in ['Type', 'SubType__c', 'Sub_type__c', 'Confidence', 'Flag']:
        if col in original_fields:
            original_fields.remove(col)

    fieldnames = original_fields + ['Type', 'SubType__c', 'Flag']

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, 'w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction='ignore')
        writer.writeheader()
        for i, row in enumerate(rows):
            out_row = {k: row.get(k, '') for k in original_fields}
            out_row['Type'] = types[i]
            out_row['SubType__c'] = subtypes[i]
            out_row['Flag'] = flags[i]
            writer.writerow(out_row)

    return output_path


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description='Two-Pass CSV Classifier')
    parser.add_argument('--input', required=True, help='Input CSV path')
    parser.add_argument('--output', help='Output CSV path (default: outbox/<name>_classified.csv)')
    parser.add_argument('--taxonomy', default=str(TAXONOMY_PATH), help='Path to taxonomy.json')
    parser.add_argument('--ollama-url', default='http://ollama:11434', help='Ollama base URL')
    parser.add_argument('--model', default='llama3.1:8b', help='Ollama model name')
    parser.add_argument('--batch-size', type=int, default=15, help='Rows per LLM batch (default 15)')
    args = parser.parse_args()

    input_path = Path(args.input)
    if not input_path.exists():
        print(json.dumps({'error': f'Input file not found: {args.input}'}))
        sys.exit(1)

    # Determine output path
    if args.output:
        output_path = Path(args.output)
    else:
        outbox = input_path.parent.parent / 'outbox'
        if not outbox.exists():
            outbox = Path('/home/node/.openclaw/workspace/outbox')
        output_path = outbox / f'{input_path.stem}_classified.csv'

    # Load taxonomy
    taxonomy = load_taxonomy(args.taxonomy)
    type_names = list(taxonomy.keys())
    print(f'Loaded taxonomy: {len(type_names)} types', file=sys.stderr)

    # Read input CSV
    with open(input_path, newline='', encoding='utf-8', errors='ignore') as f:
        rows = list(csv.DictReader(f))
    total = len(rows)
    print(f'Input: {total} rows from {input_path}', file=sys.stderr)

    if total == 0:
        print(json.dumps({'error': 'Empty CSV'}))
        sys.exit(1)

    # Checkpoint paths
    cp1 = CHECKPOINT_DIR / 'classify_checkpoint_pass1.json'
    cp2 = CHECKPOINT_DIR / 'classify_checkpoint_pass2.json'

    # Pass 1: Assign Type
    t_start = time.time()
    types = run_pass1(rows, type_names, args.ollama_url, args.model, args.batch_size, cp1)
    t_pass1 = time.time() - t_start

    # Pass 2: Assign SubType__c
    t_start = time.time()
    subtypes = run_pass2(rows, types, taxonomy, args.ollama_url, args.model, args.batch_size, cp2)
    t_pass2 = time.time() - t_start

    # Validate
    flags, invalid_count = validate_and_flag(types, subtypes, taxonomy)
    flagged_count = sum(1 for f in flags if f)

    # Write output
    write_output(input_path, output_path, rows, types, subtypes, flags)

    # Clean up checkpoints
    for cp in [cp1, cp2]:
        if cp.exists():
            cp.unlink()

    # Type distribution
    type_counts = {}
    for t in types:
        type_counts[t] = type_counts.get(t, 0) + 1

    # Summary
    summary = {
        'status': 'completed',
        'inputPath': str(input_path),
        'outputPath': str(output_path),
        'totalRows': total,
        'flaggedRows': flagged_count,
        'invalidFixed': invalid_count,
        'pass1Seconds': round(t_pass1, 1),
        'pass2Seconds': round(t_pass2, 1),
        'totalSeconds': round(t_pass1 + t_pass2, 1),
        'typeDistribution': dict(sorted(type_counts.items(), key=lambda x: -x[1])),
    }
    print(json.dumps(summary, indent=2))


if __name__ == '__main__':
    main()
