"""Refresh approved file hashes; new paths require an explicit --add argument."""
import argparse
import hashlib
import json
from pathlib import Path

root = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser()
parser.add_argument('--add', action='append', default=[], help='Explicitly approved new repository-support file')
args = parser.parse_args()
path = root / 'SOURCE-MAP.json'
data = json.loads(path.read_text(encoding='utf-8'))
entries = {entry['path']: entry for entry in data['files']}
for name in args.add:
    name = Path(name).as_posix()
    target = (root / name).resolve()
    assert root in target.parents and target.is_file() and name != 'SOURCE-MAP.json', name
    if name not in entries:
        entries[name] = {'path': name, 'provenance': 'repository-support',
                         'origin': 'explicitly added during repository maintenance'}
for name, entry in entries.items():
    target = root / name
    assert target.is_file() and not target.is_symlink(), name
    entry['sha256'] = hashlib.sha256(target.read_bytes()).hexdigest()
    if entry.get('source_sha256') and entry['source_sha256'] != entry['sha256']:
        entry['adaptation'] = 'Repository maintenance or portable test paths; compare with captured source hash.'
data['files'] = [entries[name] for name in sorted(entries)]
path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
print(f'Updated hashes for {len(entries)} approved source files.')
