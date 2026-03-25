# CLASSIFY CSV — TWO-PASS LLM CLASSIFICATION

Classify the attached CSV using the two-pass classifier script. Follow this process exactly:

1. Run the classifier:
   ```bash
   python3 /home/node/ferguson/bin/classify_csv.py \
     --input <path_to_attached_csv> \
     --output outbox/<filename>_classified.csv \
     --taxonomy /home/node/.openclaw/workspace/skills/csv-classifier/taxonomy.json \
     --ollama-url http://ollama:11434 \
     --model llama3.1:8b \
     --batch-size 15
   ```
   This script performs both passes (Type then SubType__c), validates, checkpoints, and writes the output.

2. Run the taxonomy validator:
   ```bash
   python3 /home/node/ferguson/bin/classification_validator.py \
     --input outbox/<filename>_classified.csv \
     --taxonomy /home/node/.openclaw/workspace/skills/csv-classifier/taxonomy.json \
     --fix
   ```

3. Report: total rows, rows per Type, flagged count, validation rate. Return the classified CSV as a file attachment.

No keyword matching. No deterministic fallbacks. Every classification must be LLM inference. Do not summarize the workflow or explain your approach — execute and report results only.
