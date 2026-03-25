#!/usr/bin/env python3
import csv, json, uuid, datetime
from pathlib import Path

DATA = Path('/home/node/ferguson/mission-control-data')
TASKS = DATA / 'tasks.json'
ACTIVITY = DATA / 'activity.json'
JOBS = DATA / 'classification-jobs.json'
CHECKPOINTS = DATA / 'checkpoints'
OUTBOX = DATA / 'outbox'
INBOXES = [DATA / 'inbox', Path('/home/node/.openclaw/workspace/inbox')]

for p in [DATA / 'inbox', CHECKPOINTS, OUTBOX]:
    p.mkdir(parents=True, exist_ok=True)

def now():
    return datetime.datetime.utcnow().replace(microsecond=0).isoformat() + 'Z'

def load(path, default):
    try:
        return json.loads(path.read_text())
    except Exception:
        return default

def save(path, data):
    path.write_text(json.dumps(data, indent=2))

def count_rows(path):
    try:
        with open(path, newline='', encoding='utf-8', errors='ignore') as f:
            return max(sum(1 for _ in csv.DictReader(f)), 0)
    except Exception:
        return 0

tasks = load(TASKS, {'tasks': []})
activity = load(ACTIVITY, {'events': []})
jobs = load(JOBS, {'jobs': []})
known = {job['sourcePath'] for job in jobs['jobs']}
created = []

for inbox in INBOXES:
    if not inbox.exists():
        continue
    for file in sorted(inbox.iterdir()):
        if not file.is_file() or file.suffix.lower() != '.csv':
            continue
        source = str(file)
        if source in known:
            continue
        task_id = str(uuid.uuid4())
        job_id = str(uuid.uuid4())
        output = OUTBOX / f'{file.stem}_classified.csv'
        checkpoint = CHECKPOINTS / f'{file.stem}.checkpoint.json'
        total_rows = count_rows(file)
        task = {
            'id': task_id,
            'title': f'Classify {file.name}',
            'description': f'Salesforce case classification pipeline for {file.name}',
            'assignee': 'Agent',
            'createdDate': now(),
            'status': 'In Progress'
        }
        job = {
            'id': job_id,
            'taskId': task_id,
            'sourcePath': source,
            'sourceName': file.name,
            'status': 'in_progress',
            'workerStatus': 'pending',
            'outputPath': str(output),
            'checkpointPath': str(checkpoint),
            'totalRows': total_rows,
            'processedRows': 0,
            'flaggedRows': 0,
            'createdAt': now(),
            'updatedAt': now(),
            'lastBatch': 0,
            'summary': ''
        }
        tasks['tasks'].insert(0, task)
        jobs['jobs'].insert(0, job)
        activity['events'].insert(0, {
            'id': str(uuid.uuid4()), 'timestamp': now(), 'taskId': task_id,
            'taskTitle': task['title'], 'type': 'moved', 'from': 'Backlog', 'to': 'In Progress', 'assignee': 'Agent'
        })
        activity['events'].insert(0, {
            'id': str(uuid.uuid4()), 'timestamp': now(), 'taskId': task_id,
            'taskTitle': task['title'], 'type': 'created', 'to': 'Backlog', 'assignee': 'Agent'
        })
        created.append(job)

save(TASKS, tasks)
save(ACTIVITY, {'events': activity['events'][:200]})
save(JOBS, jobs)
print(json.dumps({'created': created}, indent=2))
