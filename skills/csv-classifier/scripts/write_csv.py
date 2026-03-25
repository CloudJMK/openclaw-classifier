#!/usr/bin/env python3
"""
Merge classification results back into the original CSV.

Usage:
  python3 write_csv.py --input original.csv --output classified.csv --classifications classifications.json

The classifications.json should be a JSON array like:
  [
    {"row": 0, "type": "Access & Login", "subtype": "Google SSO"},
    {"row": 1, "type": "Billing & Payments", "subtype": "Refund"}
  ]
"""

import argparse
import csv
import json
import sys
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description="Merge classifications into CSV")
    parser.add_argument("--input", required=True, help="Original CSV file")
    parser.add_argument("--output", required=True, help="Output CSV file")
    parser.add_argument("--classifications", required=True,
                        help="JSON file with classification results (array of {row, type, subtype})")
    args = parser.parse_args()

    input_path = Path(args.input)
    if not input_path.exists():
        print(f"Error: {args.input} not found", file=sys.stderr)
        sys.exit(1)

    class_path = Path(args.classifications)
    if not class_path.exists():
        print(f"Error: {args.classifications} not found", file=sys.stderr)
        sys.exit(1)

    # Load classifications
    with open(class_path) as f:
        classifications = json.load(f)

    # Index by row number
    class_map = {}
    for entry in classifications:
        class_map[entry["row"]] = {
            "Type": entry.get("type", ""),
            "SubType__c": entry.get("subtype", ""),
        }

    # Read input CSV
    with open(input_path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        fieldnames = list(reader.fieldnames)
        rows = list(reader)

    # Add new columns
    out_fieldnames = fieldnames + ["Type", "SubType__c"]

    for i, row in enumerate(rows):
        if i in class_map:
            row["Type"] = class_map[i]["Type"]
            row["SubType__c"] = class_map[i]["SubType__c"]
        else:
            row["Type"] = "MISSING"
            row["SubType__c"] = "MISSING"

    # Write output
    with open(args.output, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=out_fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    classified = sum(1 for r in rows if r.get("Type") != "MISSING")
    print(f"Done: {classified}/{len(rows)} rows classified")
    print(f"Output: {args.output}")


if __name__ == "__main__":
    main()
