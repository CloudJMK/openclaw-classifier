#!/usr/bin/env python3
"""
Parse case_object_info.json (from Salesforce UI API)
and produce a dependency reference document.

Usage:
    python3 parse_picklist_dependencies.py case_object_info.json [--output-dir DIR]

Outputs:
    - taxonomy.json          (replaces the skill's taxonomy with real SF data)
    - case_picklist_map.json (full RT -> Type -> SubType map)
    - case_picklist_reference.md (human-readable reference)
"""

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path


def parse(filepath):
    with open(filepath, 'r') as f:
        data = json.load(f)

    # Build Record Type ID -> Name map
    rt_map = {}
    for rt_id, rt_info in data.get('recordTypeInfos', {}).items():
        name = rt_info.get('name', rt_id)
        if name == 'Master':
            continue
        rt_map[rt_id] = name

    # Structure: { record_type_name: { type_value: [sub_type_values] } }
    result = {}

    type_field = data.get('fields', {}).get('Type', {})
    subtype_field = data.get('fields', {}).get('Sub_Type__c', {})

    type_picklists = type_field.get('picklistValues', {})
    subtype_picklists = subtype_field.get('picklistValues', {})

    for rt_id, rt_name in sorted(rt_map.items(), key=lambda x: x[1]):
        result[rt_name] = {}

        type_data = type_picklists.get(rt_id, {})
        type_values = [v['value'] for v in type_data.get('values', []) if v.get('value')]

        subtype_data = subtype_picklists.get(rt_id, {})
        controller_values = subtype_data.get('controllerValues', {})
        subtype_values = subtype_data.get('values', [])

        # Invert controller map: index -> Type value
        index_to_type = {idx: tv for tv, idx in controller_values.items()}

        # Build Type -> [Sub_Type__c] mapping
        type_to_subtypes = defaultdict(list)
        for sv in subtype_values:
            sub_label = sv.get('label', sv.get('value', ''))
            sub_value = sv.get('value', '')
            valid_for = sv.get('validFor', [])
            for idx in valid_for:
                parent_type = index_to_type.get(idx, f'Unknown(index={idx})')
                type_to_subtypes[parent_type].append({
                    'label': sub_label,
                    'value': sub_value
                })

        for tv in type_values:
            subtypes = type_to_subtypes.get(tv, [])
            result[rt_name][tv] = subtypes

    return result


def build_taxonomy_json(result):
    """Convert SF picklist data into the skill's taxonomy.json format.

    Merges across all Record Types to create a unified taxonomy,
    since the classifier doesn't know the Record Type at classification time.
    """
    # Merge all Record Types: collect all subtypes per Type
    merged = defaultdict(set)
    for rt_name, type_map in result.items():
        for type_val, subtypes in type_map.items():
            for st in subtypes:
                merged[type_val].add(st['value'])

    types = []
    for type_val in sorted(merged.keys()):
        subtypes = sorted(merged[type_val])
        # Generate keywords from type name and subtype names
        keywords = set()
        for word in type_val.lower().replace('&', '').replace('/', ' ').split():
            if len(word) > 2:
                keywords.add(word)
        for st in subtypes:
            for word in st.lower().replace('_', ' ').replace('/', ' ').split():
                if len(word) > 2:
                    keywords.add(word)

        types.append({
            "type": type_val,
            "subtypes": subtypes,
            "keywords": sorted(keywords)
        })

    return {"types": types}


def write_taxonomy(result, output_path):
    """Write the skill-compatible taxonomy.json."""
    taxonomy = build_taxonomy_json(result)
    with open(output_path, 'w') as f:
        json.dump(taxonomy, f, indent=2)
    print(f'[OK] Taxonomy written to: {output_path}')
    type_count = len(taxonomy['types'])
    sub_count = sum(len(t['subtypes']) for t in taxonomy['types'])
    print(f'     {type_count} Types, {sub_count} total SubType values')


def write_full_map(result, output_path):
    """Write the full RT -> Type -> SubType JSON map."""
    simplified = {}
    for rt_name, type_map in result.items():
        simplified[rt_name] = {}
        for type_val, subtypes in type_map.items():
            simplified[rt_name][type_val] = [st['value'] for st in subtypes]

    with open(output_path, 'w') as f:
        json.dump(simplified, f, indent=2, sort_keys=True)
    print(f'[OK] Full picklist map written to: {output_path}')


def write_markdown(result, output_path):
    """Write human-readable reference doc."""
    lines = [
        '# Case Picklist Dependency Reference',
        '',
        'Record Type -> Type -> Sub_Type__c mapping.',
        f'Auto-generated from Salesforce UI API.',
        '',
        '---',
        ''
    ]

    for rt_name in sorted(result.keys()):
        lines.append(f'## Record Type: {rt_name}')
        lines.append('')
        type_map = result[rt_name]

        if not type_map:
            lines.append('_No Type values assigned to this Record Type._')
            lines.append('')
            continue

        for type_val in sorted(type_map.keys()):
            subtypes = type_map[type_val]
            lines.append(f'### Type: {type_val}')
            lines.append('')

            if subtypes:
                for st in sorted(subtypes, key=lambda x: x['label']):
                    api_note = f' (`{st["value"]}`)' if st['value'] != st['label'] else ''
                    lines.append(f'- {st["label"]}{api_note}')
            else:
                lines.append('- _(no Sub_Type__c values)_')

            lines.append('')

        lines.append('---')
        lines.append('')

    with open(output_path, 'w') as f:
        f.write('\n'.join(lines))
    print(f'[OK] Markdown reference written to: {output_path}')


def main():
    parser = argparse.ArgumentParser(description='Parse Salesforce Case picklist dependencies')
    parser.add_argument('input', help='Path to case_object_info.json')
    parser.add_argument('--output-dir', default='.', help='Directory for output files')
    args = parser.parse_args()

    input_path = Path(args.input)
    if not input_path.exists():
        print(f'Error: {args.input} not found', file=sys.stderr)
        sys.exit(1)

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    result = parse(str(input_path))

    # Write all outputs
    write_taxonomy(result, output_dir / 'taxonomy.json')
    write_full_map(result, output_dir / 'case_picklist_map.json')
    write_markdown(result, output_dir / 'case_picklist_reference.md')

    # Summary
    print(f'\nSummary by Record Type:')
    for rt_name in sorted(result.keys()):
        type_count = len(result[rt_name])
        sub_count = sum(len(v) for v in result[rt_name].values())
        print(f'  {rt_name}: {type_count} Types, {sub_count} Sub_Type__c mappings')


if __name__ == '__main__':
    main()
