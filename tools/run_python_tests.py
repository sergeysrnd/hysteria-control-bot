"""Offline tests only; all panels and Telegram transports are isolated doubles."""
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
env = dict(os.environ)
env['PYTHONPATH'] = str(ROOT / 'bot')
env['PYTHONUTF8'] = '1'
for key in ('BOT_FILE', 'BOT_BASELINE', 'CAP_FILE', 'NAV_FILE', 'NAV_TEST_FILE'):
    env.pop(key, None)
commands = [
    [sys.executable, '-m', 'unittest', 'discover', '-s', 'tests', '-p', 'test_*.py', '-q'],
    [sys.executable, '-m', 'unittest', 'discover', '-s', 'tests/bot', '-p', 'test_auth.py', '-q'],
    [sys.executable, 'tests/run_bot_regression.py'],
]
for command in commands:
    subprocess.run(command, cwd=ROOT, env=env, check=True)
