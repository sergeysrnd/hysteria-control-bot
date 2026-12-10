"""Verify the source allowlist, content hashes and obvious credential exclusions."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]
data = json.loads((ROOT / 'SOURCE-MAP.json').read_text(encoding='utf-8'))
assert data['visibility'] == 'public'
assert data['authorization'] == 'User approved public publication of the sanitized source in the current chat.'
expected = {entry['path']: entry for entry in data['files']}
assert len(expected) == len(data['files']), 'Duplicate allowlist path'
skip = {'.git', 'node_modules', 'dist', '__pycache__', '.venv', 'venv', 'coverage'}
actual = set()
for directory, dirs, files in os.walk(ROOT):
    dirs[:] = [name for name in dirs if name not in skip]
    for name in files:
        path = Path(directory) / name
        if path.suffix == '.pyc':
            continue
        actual.add(path.relative_to(ROOT).as_posix())
assert actual == set(expected) | {'SOURCE-MAP.json'}, 'Source allowlist differs from working files'
for name, entry in expected.items():
    relative = Path(name)
    assert not relative.is_absolute() and '..' not in relative.parts
    path = ROOT / relative
    assert not path.is_symlink(), name
    assert entry['provenance'] in {'deployed-owned-source', 'local-owned-source', 'repository-support'}
    assert hashlib.sha256(path.read_bytes()).hexdigest() == entry['sha256'], 'Content changed: ' + name
    assert path.name not in {'settings.json', 'split-template.json', 'state.json', 'known_hosts'}
    assert path.suffix not in {'.db', '.pem', '.key', '.p12', '.pfx', '.zip', '.gz', '.pyc'}
    text = path.read_text(encoding='utf-8')
    assert not re.search(r'-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----', text), name
    assert not re.search(r'\b\d{8,12}:[A-Za-z0-9_-]{35}\b', text), name
if (ROOT / '.git').exists():
    tracked = set(subprocess.check_output(['git', 'ls-files', '-z'], cwd=ROOT).decode().split('\0')) - {''}
    if tracked:
        assert tracked == actual, 'Tracked Git files differ from source allowlist'
settings = json.loads((ROOT / 'config/settings.example.json').read_text(encoding='utf-8'))
assert settings['owner_id'] == 0 and settings['bot_token'] == 'YOUR_TELEGRAM_BOT_TOKEN'
assert settings['server'] == '192.0.2.10' and settings['replica']['server'] == '192.0.2.20'
assert json.loads((ROOT / 'package.json').read_text())['private'] is True
print(f'Source package verified: {len(actual)} files; allowlist, hashes and credential exclusions passed.')
