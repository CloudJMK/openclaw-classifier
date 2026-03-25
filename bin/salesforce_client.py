#!/usr/bin/env python3
"""
Salesforce client for Ferguson — JWT Bearer auth + SOQL queries.

Usage:
  python3 salesforce_client.py query "SELECT Id, Subject FROM Case LIMIT 5"
  python3 salesforce_client.py get Case 500xxxxxxxxxxxx
  python3 salesforce_client.py search "FIND {password reset} IN ALL FIELDS RETURNING Case(Id, Subject)"
  python3 salesforce_client.py describe Case
  python3 salesforce_client.py export "SELECT Id, Subject, Description FROM Case" output.csv
  python3 salesforce_client.py test

Environment variables (set in docker-compose):
  SF_CLIENT_ID        — Connected App Consumer Key
  SF_USERNAME         — Salesforce username
  SF_INSTANCE_URL     — e.g. https://yourorg.my.salesforce.com
  SF_PRIVATE_KEY_PATH — path to the JWT private key PEM file
"""
import json, os, sys

def _require_env(name):
    val = os.environ.get(name, '').strip()
    if not val:
        print(json.dumps({'error': f'Missing environment variable: {name}'}))
        sys.exit(1)
    return val

def connect():
    """Authenticate via JWT Bearer and return a Salesforce instance."""
    from simple_salesforce import Salesforce

    client_id = _require_env('SF_CLIENT_ID')
    username = _require_env('SF_USERNAME')
    instance_url = _require_env('SF_INSTANCE_URL')
    key_path = _require_env('SF_PRIVATE_KEY_PATH')

    with open(key_path, 'r') as f:
        private_key = f.read()

    # Extract the My Domain prefix (e.g. "ixl.my" from "https://ixl.my.salesforce.com")
    host = instance_url.replace('https://', '').replace('http://', '').rstrip('/')
    domain = host.replace('.salesforce.com', '')

    sf = Salesforce(
        username=username,
        consumer_key=client_id,
        privatekey=private_key,
        domain=domain,
    )
    return sf

def cmd_query(sf, soql):
    """Run a SOQL query and return all records (handles pagination)."""
    result = sf.query_all(soql)
    records = result.get('records', [])
    # Strip Salesforce metadata attributes for cleaner output
    for r in records:
        r.pop('attributes', None)
    return {
        'totalSize': result.get('totalSize', len(records)),
        'records': records,
    }

def cmd_get(sf, sobject, record_id):
    """Get a single record by SObject type and Id."""
    obj = getattr(sf, sobject)
    result = obj.get(record_id)
    result.pop('attributes', None)
    return result

def cmd_search(sf, sosl):
    """Run a SOSL search."""
    result = sf.search(sosl)
    records = result.get('searchRecords', [])
    for r in records:
        r.pop('attributes', None)
    return {'searchRecords': records}

def cmd_describe(sf, sobject):
    """Describe an SObject — returns field names, types, and labels."""
    obj = getattr(sf, sobject)
    desc = obj.describe()
    fields = [
        {
            'name': f['name'],
            'label': f['label'],
            'type': f['type'],
            'length': f.get('length'),
            'picklistValues': [v['value'] for v in f.get('picklistValues', []) if v.get('active')],
        }
        for f in desc.get('fields', [])
    ]
    return {
        'name': desc.get('name'),
        'label': desc.get('label'),
        'fieldCount': len(fields),
        'fields': fields,
    }

def cmd_export(sf, soql, output_path):
    """Export SOQL results to CSV using REST pagination.

    For very large exports (100k+), consider using Salesforce Data Loader
    or Bulk API directly. This uses query_all() which handles pagination
    transparently but loads all records into memory.

    Usage:
      python3 salesforce_client.py export "SELECT Id, Subject, Description, Type, Sub_Type__c FROM Case" cases.csv
    """
    import csv as csv_mod

    print(f'[export] Running query...', file=sys.stderr)
    result = sf.query_all(soql)
    records = result.get('records', [])
    total = result.get('totalSize', len(records))
    print(f'[export] Fetched {len(records)} of {total} records', file=sys.stderr)

    if not records:
        return {'status': 'empty', 'totalSize': 0, 'output': output_path}

    # Strip Salesforce metadata
    for r in records:
        r.pop('attributes', None)

    # Write CSV
    fieldnames = list(records[0].keys())
    with open(output_path, 'w', newline='', encoding='utf-8') as f:
        writer = csv_mod.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(records)

    print(f'[export] Wrote {len(records)} rows to {output_path}', file=sys.stderr)
    return {
        'status': 'completed',
        'totalSize': total,
        'rowsWritten': len(records),
        'output': output_path,
        'columns': fieldnames,
    }

def cmd_test(sf):
    """Test the connection by querying org limits."""
    limits = sf.limits()
    daily_api = limits.get('DailyApiRequests', {})
    return {
        'status': 'connected',
        'instanceUrl': sf.sf_instance,
        'apiVersion': sf.sf_version,
        'dailyApiRequests': {
            'remaining': daily_api.get('Remaining'),
            'max': daily_api.get('Max'),
        },
    }

def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)

    command = sys.argv[1].lower()

    try:
        sf = connect()
    except Exception as e:
        print(json.dumps({'error': f'Authentication failed: {str(e)}'}, indent=2))
        sys.exit(1)

    try:
        if command == 'query' and len(sys.argv) >= 3:
            result = cmd_query(sf, sys.argv[2])
        elif command == 'get' and len(sys.argv) >= 4:
            result = cmd_get(sf, sys.argv[2], sys.argv[3])
        elif command == 'search' and len(sys.argv) >= 3:
            result = cmd_search(sf, sys.argv[2])
        elif command == 'describe' and len(sys.argv) >= 3:
            result = cmd_describe(sf, sys.argv[2])
        elif command == 'export' and len(sys.argv) >= 4:
            result = cmd_export(sf, sys.argv[2], sys.argv[3])
        elif command == 'test':
            result = cmd_test(sf)
        else:
            print(json.dumps({'error': f'Unknown command or missing args: {command}', 'usage': 'query|get|search|describe|export|test'}))
            sys.exit(1)

        print(json.dumps(result, indent=2, default=str))

    except Exception as e:
        print(json.dumps({'error': str(e)}, indent=2))
        sys.exit(1)

if __name__ == '__main__':
    main()
