#!/usr/bin/env bash
#
# Refresh the csv-classifier taxonomy from Salesforce.
#
# Usage:
#   ./refresh_taxonomy.sh [--org ALIAS]
#
# Pulls the latest Case picklist dependencies from the Salesforce UI API
# and regenerates taxonomy.json + reference docs.
#

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
SKILL_DIR="$(dirname "$SCRIPT_DIR")"
ORG_ALIAS="${1:---target-org}"
ORG_VALUE="${2:-my-org}"

# If first arg is --org, use second arg as alias
if [[ "${1:-}" == "--org" ]]; then
    ORG_ALIAS="--target-org"
    ORG_VALUE="${2:-my-org}"
fi

echo "=== Refreshing taxonomy from Salesforce ==="
echo "Org: ${ORG_VALUE}"
echo "Skill dir: ${SKILL_DIR}"
echo ""

# Pull UI API object info
TEMP_JSON=$(mktemp /tmp/case_object_info.XXXXXX.json)
echo "Pulling Case object info from UI API..."
sf api request rest "/services/data/v62.0/ui-api/object-info/Case" \
    "${ORG_ALIAS}" "${ORG_VALUE}" > "${TEMP_JSON}"

echo "Parsing picklist dependencies..."
python3 "${SCRIPT_DIR}/parse_picklist_dependencies.py" "${TEMP_JSON}" \
    --output-dir "${SKILL_DIR}"

# Keep a copy of the raw API response
cp "${TEMP_JSON}" "${SKILL_DIR}/case_object_info.json"
echo ""
echo "[OK] Raw API response saved to: ${SKILL_DIR}/case_object_info.json"

# Clean up
rm -f "${TEMP_JSON}"

echo ""
echo "=== Done! Taxonomy updated. ==="
echo "Files updated:"
echo "  ${SKILL_DIR}/taxonomy.json"
echo "  ${SKILL_DIR}/case_picklist_map.json"
echo "  ${SKILL_DIR}/case_picklist_reference.md"
echo "  ${SKILL_DIR}/case_object_info.json"
