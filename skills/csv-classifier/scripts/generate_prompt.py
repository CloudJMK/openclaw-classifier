#!/usr/bin/env python3
"""
Generate prompt.txt from taxonomy.json.

Keeps the classification prompt in sync with the actual Salesforce picklist
values. Run after refresh_taxonomy.sh updates taxonomy.json.

Usage:
  python3 generate_prompt.py [--taxonomy ../taxonomy.json] [--output prompt.txt]
"""
import argparse, json
from pathlib import Path

SCRIPT_DIR = Path(__file__).parent

HEADER = """\
You are a support ticket classifier for IXL Learning. Given a ticket's Subject and Description, assign exactly one Type and one SubType.

RULES:
1. Pick the BEST-FIT Type from the TAXONOMY below. Use the EXACT spelling shown.
2. If that Type has SubTypes listed, pick the best-fit SubType. Use the EXACT spelling.
3. If the Type has no SubTypes listed, set SubType to "".
4. If a ticket could fit multiple Types, choose the most specific to the core issue.
5. "Multiplication.com" and related Types apply ONLY to multiplication.com product issues.
6. Use "Information" only when no other Type fits at all.
7. Spam and unsolicited marketing emails: Type = "SPAM".
8. NEVER invent a Type or SubType. Every value MUST appear in the TAXONOMY below.

TAXONOMY (Type: SubType1 | SubType2 | ...):
"""

EXAMPLES = """
EXAMPLES:

Subject: "Can't sign in"
Description: "Google SSO keeps failing for teachers and students"
Answer: {"type": "Google SSO", "subtype": ""}

Subject: "Refund request"
Description: "Charged twice for annual school license"
Answer: {"type": "Refund", "subtype": ""}

Subject: "Roster import failed"
Description: "Clever sync not bringing in new students"
Answer: {"type": "Clever", "subtype": ""}

Subject: "Cancel subscription"
Description: "Parent wants to cancel, not needed anymore"
Answer: {"type": "Cancel", "subtype": ""}

Subject: "IXL Quote (#1600707)"
Description: "Classroom license request from school"
Answer: {"type": "Quotes", "subtype": ""}

Subject: "App crashing on iPad"
Description: "Mobile app freezes on question 10"
Answer: {"type": "App/iTunes", "subtype": "Mobile Limbo"}

Subject: "GDPR deletion request"
Description: "Parent wants all student data removed"
Answer: {"type": "GDPR", "subtype": ""}

Subject: "Wyzant tutor payment issue"
Description: "Platform fee seems incorrect on last lesson"
Answer: {"type": "Wyzant", "subtype": "issue-platformfee"}

Subject: "Exhibition Stand Constructor spam"
Description: "Unsolicited marketing email"
Answer: {"type": "SPAM", "subtype": ""}

Subject: "Account has incomplete signup"
Description: "Accounts with incomplete signups listed"
Answer: {"type": "Incompletes/Duplicates", "subtype": "Fraud"}

Now classify this ticket. Respond with ONLY a JSON object, no other text:

Subject: "{subject}"
Description: "{description}"
Answer:
"""


def main():
    parser = argparse.ArgumentParser(description='Generate prompt.txt from taxonomy.json')
    parser.add_argument('--taxonomy', default=str(SCRIPT_DIR.parent / 'taxonomy.json'))
    parser.add_argument('--output', default=str(SCRIPT_DIR / 'prompt.txt'))
    args = parser.parse_args()

    with open(args.taxonomy) as f:
        data = json.load(f)

    lines = [HEADER]
    for entry in data['types']:
        t = entry['type']
        subs = entry.get('subtypes', [])
        if subs:
            lines.append(f'{t}: {" | ".join(subs)}')
        else:
            lines.append(t)

    lines.append(EXAMPLES)

    with open(args.output, 'w') as f:
        f.write('\n'.join(lines))

    print(f'[OK] Generated {args.output} with {len(data["types"])} types')


if __name__ == '__main__':
    main()
