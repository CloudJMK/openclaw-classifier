#!/usr/bin/env python3
"""
Parse the raw Salesforce picklist data (array of record type objects)
and produce taxonomy.json, case_picklist_map.json, and case_picklist_reference.md.

Usage:
    python3 parse_raw_picklists.py [input.json] [--output-dir DIR]

If no input file specified, reads from ../case_object_info_raw.json
"""

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path


def resolve_subtypes(rt_data):
    """For a single record type, resolve Sub_type__c validFor indices to Type names."""
    type_values = [v['value'] for v in rt_data.get('Type', {}).get('values', [])]

    sub_data = rt_data.get('Sub_type__c', {})
    controller_values = sub_data.get('controllerValues', {})
    sub_values = sub_data.get('values', [])

    # Invert: index -> Type value
    index_to_type = {idx: tv for tv, idx in controller_values.items()}

    # Build Type -> [SubType] for this RT
    type_to_subs = defaultdict(list)
    for sv in sub_values:
        for idx in sv.get('validFor', []):
            parent = index_to_type.get(idx)
            if parent:
                type_to_subs[parent].append(sv['value'])

    return type_values, dict(type_to_subs)


def parse(data):
    """Parse array of RT objects into per-RT and merged structures."""
    per_rt = {}
    merged = defaultdict(set)
    all_types = set()

    for rt in data:
        name = rt['name']
        type_values, type_to_subs = resolve_subtypes(rt)

        per_rt[name] = {}
        for tv in type_values:
            all_types.add(tv)
            subs = type_to_subs.get(tv, [])
            per_rt[name][tv] = subs
            for s in subs:
                merged[tv].add(s)

    # Ensure all types appear even if they have no subtypes
    for t in all_types:
        if t not in merged:
            merged[t] = set()

    return per_rt, merged


def make_keywords(type_val, subtypes):
    """Generate keywords from type and subtype names."""
    keywords = set()
    for text in [type_val] + list(subtypes):
        for word in text.lower().replace('_', ' ').replace('/', ' ').replace('-', ' ').replace('.', ' ').split():
            if len(word) > 2 and word not in ('the', 'and', 'for', 'com', 'ixl'):
                keywords.add(word)
    return sorted(keywords)


def write_taxonomy(merged, output_path):
    """Write skill-compatible taxonomy.json."""
    types = []
    for type_val in sorted(merged.keys()):
        subtypes = sorted(merged[type_val])
        types.append({
            "type": type_val,
            "subtypes": subtypes,
            "keywords": make_keywords(type_val, subtypes)
        })

    taxonomy = {"types": types}
    with open(output_path, 'w') as f:
        json.dump(taxonomy, f, indent=2)

    type_count = len(types)
    sub_count = sum(len(t['subtypes']) for t in types)
    print(f'[OK] taxonomy.json: {type_count} Types, {sub_count} total SubType mappings')
    return taxonomy


def write_full_map(per_rt, output_path):
    """Write per-RT picklist map."""
    with open(output_path, 'w') as f:
        json.dump(per_rt, f, indent=2, sort_keys=True)
    print(f'[OK] case_picklist_map.json: {len(per_rt)} record types')


def write_reference(per_rt, merged, output_path):
    """Write human-readable reference."""
    lines = [
        '# Case Picklist Dependency Reference',
        '',
        'Auto-generated from Salesforce UI API picklist-values endpoint.',
        '',
        '## Merged Taxonomy (all Record Types combined)',
        '',
    ]

    for type_val in sorted(merged.keys()):
        subtypes = sorted(merged[type_val])
        lines.append(f'### {type_val}')
        if subtypes:
            for st in subtypes:
                lines.append(f'- {st}')
        else:
            lines.append('- _(no sub-types)_')
        lines.append('')

    lines.append('---')
    lines.append('')
    lines.append('## Per Record Type Breakdown')
    lines.append('')

    for rt_name in sorted(per_rt.keys()):
        type_map = per_rt[rt_name]
        lines.append(f'### {rt_name}')
        lines.append('')
        if not type_map:
            lines.append('_No types assigned._')
            lines.append('')
            continue
        for tv in sorted(type_map.keys()):
            subs = type_map[tv]
            if subs:
                lines.append(f'- **{tv}**: {", ".join(sorted(subs))}')
            else:
                lines.append(f'- **{tv}**')
        lines.append('')

    with open(output_path, 'w') as f:
        f.write('\n'.join(lines))
    print(f'[OK] case_picklist_reference.md')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('input', nargs='?', default=None)
    parser.add_argument('--output-dir', default=None)
    args = parser.parse_args()

    script_dir = Path(__file__).parent
    skill_dir = script_dir.parent

    input_path = Path(args.input) if args.input else skill_dir / 'case_object_info_raw.json'
    output_dir = Path(args.output_dir) if args.output_dir else skill_dir

    if not input_path.exists():
        print(f'Error: {input_path} not found', file=sys.stderr)
        sys.exit(1)

    with open(input_path) as f:
        data = json.load(f)

    print(f'Loaded {len(data)} record types')

    per_rt, merged = parse(data)

    write_taxonomy(merged, output_dir / 'taxonomy.json')
    write_full_map(per_rt, output_dir / 'case_picklist_map.json')
    write_reference(per_rt, merged, output_dir / 'case_picklist_reference.md')

    print(f'\nSummary:')
    print(f'  Unique Type values: {len(merged)}')
    print(f'  Types with sub-types: {sum(1 for v in merged.values() if v)}')
    print(f'  Types without sub-types: {sum(1 for v in merged.values() if not v)}')


if __name__ == '__main__':
    main()
