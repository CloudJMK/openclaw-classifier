#!/usr/bin/env python3
"""
Classification Reviewer — QA spot-check of csv-classifier output.

Reviews ALL flagged rows (per-row deep reasoning) + a statistical sample
of unflagged rows (batched 15 rows/LLM call). Generates validated
exemplars for few-shot prompting and Qdrant RAG.

Scalability:
  - Statistical sampling: ~384 unflagged rows gives 95% confidence ±5%
    at any population size (2k, 100k, 4M — all ~384).
  - Batched prompts: sampled rows sent 15 at a time → ~25 LLM calls
    instead of ~384 individual calls.
  - Flagged rows: per-row deep reasoning (these need the most scrutiny).
  - Checkpoint file: progress saved after each batch so background jobs
    can survive session drops.

Usage:
  python3 classification_reviewer.py \
    --input outbox/tickets_classified.csv \
    --taxonomy /path/to/taxonomy.json \
    --exemplars /path/to/exemplars.jsonl \
    --ollama-url http://ollama:11434 \
    --qdrant-url http://qdrant:6333
"""
import argparse, csv, json, math, random, uuid, datetime, urllib.request, sys
from pathlib import Path

# ── Defaults ──────────────────────────────────────────────────────────
OLLAMA_MODEL = 'llama3.1:8b'
QDRANT_COLLECTION = 'classification_exemplars'
EMBEDDING_MODEL = 'nomic-embed-text:v1.5'
BATCH_SIZE = 5           # rows per LLM call for batched review
MAX_SAMPLE = 384         # statistical sample cap (95% confidence ±5%)
CHECKPOINT_PATH = '/tmp/reviewer_checkpoint.json'

def now():
    return datetime.datetime.utcnow().replace(microsecond=0).isoformat() + 'Z'

def stat_sample_size(population, confidence_z=1.96, margin=0.05, p=0.5):
    """Cochran's formula: sample size for finite population."""
    if population <= 0:
        return 0
    n0 = (confidence_z ** 2 * p * (1 - p)) / (margin ** 2)  # infinite pop
    n = n0 / (1 + (n0 - 1) / population)                     # finite correction
    return min(int(math.ceil(n)), population)

# ── Ollama helpers ────────────────────────────────────────────────────

def ollama_json(ollama_url, prompt, timeout=300):
    req = urllib.request.Request(
        f'{ollama_url}/api/generate',
        data=json.dumps({
            'model': OLLAMA_MODEL,
            'prompt': prompt,
            'stream': False,
            'format': 'json',
            'options': {'temperature': 0}
        }).encode(),
        headers={'Content-Type': 'application/json'}
    )
    resp = json.loads(urllib.request.urlopen(req, timeout=timeout).read().decode())
    return json.loads(resp.get('response', '').strip())

def ollama_embed(ollama_url, text):
    req = urllib.request.Request(
        f'{ollama_url}/api/embed',
        data=json.dumps({
            'model': EMBEDDING_MODEL,
            'input': f'search_document: {text}'
        }).encode(),
        headers={'Content-Type': 'application/json'}
    )
    resp = json.loads(urllib.request.urlopen(req, timeout=120).read().decode())
    embeddings = resp.get('embeddings', [])
    return embeddings[0] if embeddings else None

# ── Qdrant helpers ────────────────────────────────────────────────────

def ensure_qdrant_collection(qdrant_url):
    """Create the classification_exemplars collection if it doesn't exist."""
    try:
        req = urllib.request.Request(f'{qdrant_url}/collections/{QDRANT_COLLECTION}')
        urllib.request.urlopen(req, timeout=10)
        return
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
    req = urllib.request.Request(
        f'{qdrant_url}/collections/{QDRANT_COLLECTION}',
        data=json.dumps({
            'vectors': {'size': 384, 'distance': 'Cosine'}
        }).encode(),
        headers={'Content-Type': 'application/json'},
        method='PUT'
    )
    urllib.request.urlopen(req, timeout=30)
    print(f'[reviewer] Created Qdrant collection: {QDRANT_COLLECTION}')

def upsert_exemplar_vector(qdrant_url, ollama_url, exemplar):
    """Embed and upsert a single exemplar into Qdrant."""
    text = f"{exemplar['subject']} {exemplar.get('description', '')}"
    vector = ollama_embed(ollama_url, text)
    if not vector:
        print(f'[reviewer] WARNING: Failed to embed exemplar, skipping Qdrant upsert')
        return
    point_id = str(uuid.uuid4())
    req = urllib.request.Request(
        f'{qdrant_url}/collections/{QDRANT_COLLECTION}/points?wait=true',
        data=json.dumps({
            'points': [{
                'id': point_id,
                'vector': vector,
                'payload': exemplar,
            }]
        }).encode(),
        headers={'Content-Type': 'application/json'},
        method='PUT'
    )
    urllib.request.urlopen(req, timeout=30)

# ── Taxonomy loader ──────────────────────────────────────────────────

def load_taxonomy(path):
    with open(path, encoding='utf-8') as f:
        data = json.load(f)
    types = data.get('types', [])
    valid = {t['type']: t.get('subtypes', []) for t in types}
    all_types = [t['type'] for t in types]
    return valid, all_types

def taxonomy_block(all_types, valid):
    """Build a compact taxonomy string for prompts."""
    lines = []
    for t in all_types:
        subs = valid.get(t, [])
        if subs:
            lines.append(f'  {t} → {", ".join(subs)}')
        else:
            lines.append(f'  {t}')
    return '\n'.join(lines)

# ── Row selection ────────────────────────────────────────────────────

def select_rows_for_review(rows, max_sample=MAX_SAMPLE):
    """Select ALL flagged rows + statistical random sample of unflagged."""
    flagged = []
    unflagged = []
    for i, row in enumerate(rows):
        if row.get('Flag', '').strip():
            flagged.append(i)
        else:
            unflagged.append(i)

    # Statistical sample of unflagged
    sample_n = stat_sample_size(len(unflagged))
    sample_n = min(sample_n, max_sample)
    if sample_n < len(unflagged):
        random.seed(42)  # reproducible
        sampled = sorted(random.sample(unflagged, sample_n))
    else:
        sampled = unflagged

    return flagged, sampled

# ── Per-row deep review (for flagged rows) ───────────────────────────

def review_row_deep(ollama_url, row, all_types, valid, tax_block):
    """Deep per-row review: independent classify → compare → tiebreak."""
    subject = row.get('Subject', '')
    description = row.get('Description', '')
    classifier_type = row.get('Type', '')
    classifier_sub = row.get('SubType__c', row.get('Sub_type__c', ''))

    # Independent classification
    prompt = (
        'You are a senior support ticket analyst. Carefully read the ticket below '
        'and determine the best classification.\n\n'
        'INSTRUCTIONS:\n'
        '1. Read the Subject and Description thoroughly.\n'
        '2. Identify the customer\'s CORE problem or request — not surface keywords.\n'
        '3. Consider: What product/feature is involved? What action is the customer requesting? '
        'What is the root cause of their issue?\n'
        '4. Choose the Type that best matches the core intent.\n'
        '5. If that Type has subtypes, choose the best matching SubType.\n'
        '6. Explain your reasoning in 1-2 sentences.\n\n'
        'Return strict JSON:\n'
        '{"Type": "...", "SubType__c": "...", "reasoning": "..."}\n\n'
        'If the Type has no subtypes, set SubType__c to "".\n\n'
        f'TAXONOMY:\n{tax_block}\n\n'
        f'TICKET:\nSubject: {subject}\nDescription: {description}\n'
    )
    try:
        result = ollama_json(ollama_url, prompt)
        rev_type = result.get('Type', '')
        rev_sub = result.get('SubType__c', '')
        rev_reasoning = result.get('reasoning', '')
    except Exception as e:
        return {
            'status': 'unreviewed',
            'note': f'Reviewer failed: {e}',
            'final_type': classifier_type,
            'final_sub': classifier_sub,
            'reasoning': str(e),
            'classifier_agreed': None,
        }

    if rev_type not in valid:
        return {
            'status': 'unreviewed',
            'note': f'Invalid reviewer type: {rev_type}',
            'final_type': classifier_type,
            'final_sub': classifier_sub,
            'reasoning': rev_reasoning,
            'classifier_agreed': None,
        }
    if rev_sub and rev_sub not in valid.get(rev_type, []):
        rev_sub = ''

    # Agree?
    if rev_type == classifier_type and rev_sub == classifier_sub:
        return {
            'status': 'confirmed',
            'note': '',
            'final_type': classifier_type,
            'final_sub': classifier_sub,
            'reasoning': rev_reasoning,
            'classifier_agreed': True,
        }

    # Tiebreak
    tb_prompt = (
        'Two analysts classified the same support ticket differently. '
        'You must decide which classification is better.\n\n'
        f'TICKET:\nSubject: {subject}\nDescription: {description}\n\n'
        f'ANALYST A (Classifier): Type={classifier_type}, SubType={classifier_sub}\n'
        f'ANALYST B (Reviewer): Type={rev_type}, SubType={rev_sub}\n'
        f'  Reasoning: {rev_reasoning}\n\n'
        'Which better captures the customer\'s core issue?\n\n'
        'Return strict JSON:\n'
        '{"winner": "A" or "B", "Type": "...", "SubType__c": "...", '
        '"reasoning": "1-2 sentence explanation"}\n'
    )
    try:
        tb = ollama_json(ollama_url, tb_prompt)
    except Exception as e:
        tb = {'winner': 'B', 'Type': rev_type, 'SubType__c': rev_sub,
              'reasoning': f'Tiebreak failed ({e}), defaulting to reviewer'}

    final_type = tb.get('Type', rev_type if tb.get('winner') == 'B' else classifier_type)
    final_sub = tb.get('SubType__c', rev_sub if tb.get('winner') == 'B' else classifier_sub)
    tb_reasoning = tb.get('reasoning', rev_reasoning)

    if final_type not in valid:
        final_type = classifier_type
        final_sub = classifier_sub
        tb_reasoning += ' (tiebreak type invalid, reverted to classifier)'
    if final_sub and final_sub not in valid.get(final_type, []):
        final_sub = ''

    corrected = (final_type != classifier_type or final_sub != classifier_sub)
    return {
        'status': 'corrected' if corrected else 'confirmed',
        'note': f'Tiebreak ({tb.get("winner", "?")}): {tb_reasoning}' if corrected else '',
        'final_type': final_type,
        'final_sub': final_sub,
        'reasoning': tb_reasoning,
        'classifier_agreed': not corrected,
        'original_type': classifier_type,
        'original_sub': classifier_sub,
    }

# ── Batched review (for sampled rows) ────────────────────────────────

def review_batch(ollama_url, batch_rows, batch_indices, all_types, valid, tax_block):
    """Review a batch of rows in a single LLM call. Returns list of results."""
    # Build ticket list for prompt
    ticket_lines = []
    for seq, (row, idx) in enumerate(zip(batch_rows, batch_indices)):
        subject = row.get('Subject', '')[:120]
        description = row.get('Description', '')[:200]
        c_type = row.get('Type', '')
        c_sub = row.get('SubType__c', row.get('Sub_type__c', ''))
        ticket_lines.append(
            f'TICKET {seq}: Subject: {subject}\n'
            f'  Description: {description}\n'
            f'  Classifier: Type={c_type}, SubType={c_sub}'
        )
    tickets_block = '\n'.join(ticket_lines)

    # Compact taxonomy: just type names (batch reviewer evaluates existing
    # classifications, doesn't need full subtype lists)
    types_list = ', '.join(all_types)

    prompt = (
        'You are reviewing support ticket classifications. For each ticket, '
        'decide if the Classifier\'s Type and SubType are correct based on the '
        'customer\'s core problem.\n\n'
        'Return JSON: {"reviews": [{"agree": true/false, "Type": "...", '
        '"SubType__c": "...", "reasoning": "..."}, ...]}\n'
        'One entry per ticket in order. If agree=true, copy the Classifier values.\n\n'
        f'Valid Types: {types_list}\n\n'
        f'{tickets_block}\n'
    )

    try:
        result = ollama_json(ollama_url, prompt, timeout=900)
        reviews = result.get('reviews', [])
    except Exception as e:
        print(f'[reviewer] ERROR: Batch review failed: {e}')
        # Return unreviewed for all rows in batch
        return [{
            'status': 'unreviewed',
            'note': f'Batch review failed: {e}',
            'final_type': row.get('Type', ''),
            'final_sub': row.get('SubType__c', row.get('Sub_type__c', '')),
            'reasoning': str(e),
            'classifier_agreed': None,
        } for row in batch_rows]

    results = []
    for seq, (row, idx) in enumerate(zip(batch_rows, batch_indices)):
        classifier_type = row.get('Type', '')
        classifier_sub = row.get('SubType__c', row.get('Sub_type__c', ''))

        if seq < len(reviews):
            rev = reviews[seq]
        else:
            results.append({
                'status': 'unreviewed',
                'note': 'Missing from batch response',
                'final_type': classifier_type,
                'final_sub': classifier_sub,
                'reasoning': '',
                'classifier_agreed': None,
            })
            continue

        agreed = rev.get('agree', True)
        rev_type = rev.get('Type', classifier_type)
        rev_sub = rev.get('SubType__c', classifier_sub)
        reasoning = rev.get('reasoning', '')

        # Validate the reviewer's suggestion
        if rev_type not in valid:
            rev_type = classifier_type
            rev_sub = classifier_sub
            reasoning += ' (reviewer type invalid, kept classifier)'
            agreed = True
        if rev_sub and rev_sub not in valid.get(rev_type, []):
            rev_sub = ''

        corrected = not agreed and (rev_type != classifier_type or rev_sub != classifier_sub)
        results.append({
            'status': 'corrected' if corrected else 'confirmed',
            'note': f'Batch review: {reasoning}' if corrected else '',
            'final_type': rev_type if not agreed else classifier_type,
            'final_sub': rev_sub if not agreed else classifier_sub,
            'reasoning': reasoning,
            'classifier_agreed': not corrected,
            'original_type': classifier_type if corrected else None,
            'original_sub': classifier_sub if corrected else None,
        })

    return results

# ── Checkpoint ───────────────────────────────────────────────────────

def save_checkpoint(path, phase, processed, total, stats):
    with open(path, 'w') as f:
        json.dump({
            'phase': phase,
            'processed': processed,
            'total': total,
            'stats': stats,
            'updatedAt': now(),
        }, f, indent=2)

# ── Main ─────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description='Classification Reviewer')
    parser.add_argument('--input', required=True, help='Classified CSV from outbox/')
    parser.add_argument('--taxonomy', required=True, help='Path to taxonomy.json')
    parser.add_argument('--exemplars', required=True, help='Path to exemplars.jsonl (append)')
    parser.add_argument('--ollama-url', default='http://ollama:11434')
    parser.add_argument('--qdrant-url', default='http://qdrant:6333')
    parser.add_argument('--skip-qdrant', action='store_true', help='Skip Qdrant ingestion')
    parser.add_argument('--max-sample', type=int, default=MAX_SAMPLE,
                        help=f'Max unflagged rows to sample (default {MAX_SAMPLE})')
    parser.add_argument('--batch-size', type=int, default=BATCH_SIZE,
                        help=f'Rows per batched LLM call (default {BATCH_SIZE})')
    args = parser.parse_args()

    input_path = Path(args.input)
    if not input_path.exists():
        print(json.dumps({'error': f'Input file not found: {args.input}'}))
        sys.exit(1)

    valid, all_types = load_taxonomy(args.taxonomy)
    tax_blk = taxonomy_block(all_types, valid)

    # Read CSV
    with open(input_path, newline='', encoding='utf-8', errors='ignore') as f:
        reader = csv.DictReader(f)
        fieldnames = list(reader.fieldnames or [])
        rows = list(reader)

    print(f'[reviewer] Loaded {len(rows)} rows from {input_path.name}')

    # Select rows
    flagged_indices, sampled_indices = select_rows_for_review(rows, args.max_sample)
    total_review = len(flagged_indices) + len(sampled_indices)
    print(f'[reviewer] Selected {total_review} rows for review '
          f'({len(flagged_indices)} flagged + {len(sampled_indices)} sampled '
          f'from {len(rows)} total)')

    # Qdrant setup
    if not args.skip_qdrant:
        try:
            ensure_qdrant_collection(args.qdrant_url)
        except Exception as e:
            print(f'[reviewer] WARNING: Qdrant setup failed ({e}), continuing without')
            args.skip_qdrant = True

    exemplar_path = Path(args.exemplars)
    exemplar_path.parent.mkdir(parents=True, exist_ok=True)

    stats = {'confirmed': 0, 'corrected': 0, 'unreviewed': 0, 'errors': 0}
    exemplars = []
    llm_calls = 0

    # ── Phase 1: Deep per-row review of flagged rows ──────────────
    if flagged_indices:
        print(f'[reviewer] Phase 1: Deep review of {len(flagged_indices)} flagged rows...')

    for idx, row_idx in enumerate(flagged_indices):
        row = rows[row_idx]
        print(f'[reviewer] Flagged {idx + 1}/{len(flagged_indices)} (row {row_idx + 1})...')

        try:
            result = review_row_deep(args.ollama_url, row, all_types, valid, tax_blk)
            llm_calls += 2 if result['status'] == 'corrected' else 1  # classify + optional tiebreak
        except Exception as e:
            print(f'[reviewer] ERROR on flagged row {row_idx}: {e}')
            stats['errors'] += 1
            rows[row_idx]['ReviewStatus'] = 'unreviewed'
            rows[row_idx]['ReviewNote'] = f'Error: {str(e)}'
            continue

        stats[result['status']] = stats.get(result['status'], 0) + 1
        rows[row_idx]['Type'] = result['final_type']
        rows[row_idx]['SubType__c'] = result['final_sub']
        rows[row_idx]['ReviewStatus'] = result['status']
        rows[row_idx]['ReviewNote'] = result.get('note', '')

        exemplars.append({
            'subject': row.get('Subject', ''),
            'description': row.get('Description', ''),
            'type': result['final_type'],
            'subtype__c': result['final_sub'],
            'reasoning': result['reasoning'],
            'source': 'reviewer',
            'review_date': datetime.date.today().isoformat(),
            'classifier_agreed': result['classifier_agreed'],
            'original_type': result.get('original_type', row.get('Type', '')),
            'original_subtype__c': result.get('original_sub',
                                              row.get('SubType__c', row.get('Sub_type__c', ''))),
        })

        if (idx + 1) % 10 == 0:
            save_checkpoint(CHECKPOINT_PATH, 'flagged', idx + 1, len(flagged_indices), stats)

    # ── Phase 2: Batched review of sampled rows ───────────────────
    if sampled_indices:
        print(f'[reviewer] Phase 2: Batched review of {len(sampled_indices)} sampled rows '
              f'(batch size {args.batch_size})...')

    batch_count = 0
    for batch_start in range(0, len(sampled_indices), args.batch_size):
        batch_idx_slice = sampled_indices[batch_start:batch_start + args.batch_size]
        batch_rows = [rows[i] for i in batch_idx_slice]
        batch_count += 1
        processed = batch_start + len(batch_idx_slice)

        print(f'[reviewer] Batch {batch_count} '
              f'({processed}/{len(sampled_indices)} sampled rows)...')

        results = review_batch(
            args.ollama_url, batch_rows, batch_idx_slice,
            all_types, valid, tax_blk
        )
        llm_calls += 1

        for (row_idx, row, result) in zip(batch_idx_slice, batch_rows, results):
            stats[result['status']] = stats.get(result['status'], 0) + 1
            rows[row_idx]['Type'] = result['final_type']
            rows[row_idx]['SubType__c'] = result['final_sub']
            rows[row_idx]['ReviewStatus'] = result['status']
            rows[row_idx]['ReviewNote'] = result.get('note', '')

            exemplars.append({
                'subject': row.get('Subject', ''),
                'description': row.get('Description', ''),
                'type': result['final_type'],
                'subtype__c': result['final_sub'],
                'reasoning': result['reasoning'],
                'source': 'reviewer-batch',
                'review_date': datetime.date.today().isoformat(),
                'classifier_agreed': result['classifier_agreed'],
                'original_type': result.get('original_type', row.get('Type', '')),
                'original_subtype__c': result.get('original_sub',
                                                  row.get('SubType__c', row.get('Sub_type__c', ''))),
            })

        save_checkpoint(CHECKPOINT_PATH, 'sampled', processed, len(sampled_indices), stats)

    # Mark unreviewed rows
    for i, row in enumerate(rows):
        if 'ReviewStatus' not in row:
            rows[i]['ReviewStatus'] = 'unreviewed'
            rows[i]['ReviewNote'] = ''

    # Write updated CSV
    out_fieldnames = fieldnames.copy()
    for col in ['ReviewStatus', 'ReviewNote']:
        if col not in out_fieldnames:
            out_fieldnames.append(col)

    with open(input_path, 'w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=out_fieldnames, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows)

    print(f'[reviewer] Updated CSV: {input_path}')

    # Append exemplars to JSONL
    with open(exemplar_path, 'a', encoding='utf-8') as f:
        for ex in exemplars:
            f.write(json.dumps(ex, ensure_ascii=False) + '\n')
    print(f'[reviewer] Wrote {len(exemplars)} exemplars to {exemplar_path}')

    # Ingest into Qdrant
    if not args.skip_qdrant and exemplars:
        ingested = 0
        for ex in exemplars:
            try:
                upsert_exemplar_vector(args.qdrant_url, args.ollama_url, ex)
                ingested += 1
            except Exception as e:
                print(f'[reviewer] WARNING: Qdrant upsert failed: {e}')
        print(f'[reviewer] Ingested {ingested}/{len(exemplars)} exemplars into Qdrant')

    # Summary
    total_reviewed = stats['confirmed'] + stats['corrected'] + stats['unreviewed']
    correction_rate = (stats['corrected'] / max(total_reviewed, 1)) * 100

    summary = {
        'totalRows': len(rows),
        'rowsReviewed': total_reviewed,
        'flaggedReviewed': len(flagged_indices),
        'sampledReviewed': len(sampled_indices),
        'confirmed': stats['confirmed'],
        'corrected': stats['corrected'],
        'unreviewed': stats['unreviewed'],
        'errors': stats['errors'],
        'correctionRate': round(correction_rate, 1),
        'exemplarsWritten': len(exemplars),
        'llmCalls': llm_calls,
        'outputPath': str(input_path),
        'samplingMethod': 'statistical',
        'confidenceLevel': '95% ±5%',
    }

    print(json.dumps(summary, indent=2))

if __name__ == '__main__':
    main()
