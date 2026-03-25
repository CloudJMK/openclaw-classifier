#!/usr/bin/env python3
"""
Fast deterministic taxonomy validator — no LLM calls.

Validates every row in a classified CSV against taxonomy.json.
Flags invalid Types and SubTypes instantly. Runs in seconds on any size CSV.

Usage:
  python3 classification_validator.py \
    --input outbox/tickets_classified.csv \
    --taxonomy /path/to/taxonomy.json

  # Auto-fix mode: replace invalid values with "INVALID:<original>"
  python3 classification_validator.py \
    --input outbox/tickets_classified.csv \
    --taxonomy /path/to/taxonomy.json \
    --fix
"""
import argparse, csv, json, sys
from pathlib import Path

def main():
    parser = argparse.ArgumentParser(description='Fast Taxonomy Validator')
    parser.add_argument('--input', required=True, help='Classified CSV')
    parser.add_argument('--taxonomy', required=True, help='Path to taxonomy.json')
    parser.add_argument('--fix', action='store_true',
                        help='Add ValidationFlag column and mark invalid rows')
    args = parser.parse_args()

    input_path = Path(args.input)
    if not input_path.exists():
        print(json.dumps({'error': f'File not found: {args.input}'}))
        sys.exit(1)

    # Load taxonomy
    with open(args.taxonomy, encoding='utf-8') as f:
        data = json.load(f)
    types = data.get('types', [])
    valid_types = {t['type'] for t in types}
    valid_subtypes = {t['type']: set(t.get('subtypes', [])) for t in types}

    # Read CSV
    with open(input_path, newline='', encoding='utf-8', errors='ignore') as f:
        reader = csv.DictReader(f)
        fieldnames = list(reader.fieldnames or [])
        rows = list(reader)

    # Validate
    invalid_type_rows = []
    invalid_subtype_rows = []
    missing_type_rows = []
    type_counts = {}
    invalid_type_values = {}

    for i, row in enumerate(rows):
        row_type = row.get('Type', '').strip()
        row_sub = row.get('SubType__c', row.get('Sub_type__c', '')).strip()

        if not row_type:
            missing_type_rows.append(i)
            rows[i]['_validation'] = 'missing_type'
            continue

        # Track type distribution
        type_counts[row_type] = type_counts.get(row_type, 0) + 1

        if row_type not in valid_types:
            invalid_type_rows.append({
                'row': i,
                'type': row_type,
                'subject': row.get('Subject', '')[:80],
            })
            invalid_type_values[row_type] = invalid_type_values.get(row_type, 0) + 1
            rows[i]['_validation'] = f'invalid_type:{row_type}'
            continue

        if row_sub and row_sub not in valid_subtypes.get(row_type, set()):
            invalid_subtype_rows.append({
                'row': i,
                'type': row_type,
                'subtype': row_sub,
                'valid_subtypes': sorted(valid_subtypes.get(row_type, set())),
                'subject': row.get('Subject', '')[:80],
            })
            rows[i]['_validation'] = f'invalid_subtype:{row_sub}'
            continue

        rows[i]['_validation'] = 'valid'

    # Fix mode: write ValidationFlag column
    if args.fix:
        out_fieldnames = fieldnames.copy()
        if 'ValidationFlag' not in out_fieldnames:
            out_fieldnames.append('ValidationFlag')

        for row in rows:
            row['ValidationFlag'] = row.pop('_validation', 'valid')

        with open(input_path, 'w', newline='', encoding='utf-8') as f:
            writer = csv.DictWriter(f, fieldnames=out_fieldnames, extrasaction='ignore')
            writer.writeheader()
            writer.writerows(rows)
        print(f'[validator] Updated CSV with ValidationFlag column: {input_path}')

    # Summary
    total = len(rows)
    valid_count = total - len(invalid_type_rows) - len(invalid_subtype_rows) - len(missing_type_rows)

    summary = {
        'totalRows': total,
        'valid': valid_count,
        'invalidTypes': len(invalid_type_rows),
        'invalidSubtypes': len(invalid_subtype_rows),
        'missingTypes': len(missing_type_rows),
        'validationRate': round((valid_count / max(total, 1)) * 100, 1),
    }

    if invalid_type_values:
        summary['invalidTypeValues'] = dict(sorted(
            invalid_type_values.items(), key=lambda x: -x[1]
        ))

    if invalid_subtype_rows:
        summary['sampleInvalidSubtypes'] = invalid_subtype_rows[:10]

    if invalid_type_rows:
        summary['sampleInvalidTypes'] = invalid_type_rows[:10]

    print(json.dumps(summary, indent=2))

if __name__ == '__main__':
    main()
