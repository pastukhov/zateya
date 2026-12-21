"""Load production service credentials from a private file and exec the service."""

import json
import os
import sys
import urllib.request
from pathlib import Path


SECRET_FILE = Path('/run/zateya.json')
ROLE_KEYS = {
    'backend': {
        'LLM_API_KEY', 'VOICE_DEVICE_TOKENS', 'VOICE_API_KEY',
        'ALICE_SKILL_ID', 'ALICE_ALLOWED_YANDEX_ID',
    },
    'semantic': {'ZATEYA_AUDIT_OPENAI_KEY'},
}


def unique_object(pairs):
    values = {}
    for key, value in pairs:
        if key in values:
            raise ValueError('duplicate configuration key')
        values[key] = value
    return values


def load_credentials(role, path):
    values = json.loads(path.read_text(encoding='utf-8'), object_pairs_hook=unique_object)
    if not isinstance(values, dict) or set(values) != ROLE_KEYS[role]:
        raise ValueError('invalid configuration keys')
    for key, value in values.items():
        if not isinstance(value, str) or '\x00' in value or (not value and key != 'VOICE_API_KEY'):
            raise ValueError('invalid configuration value')
        value.encode('utf-8')
    return values


def service_command(role, arguments):
    if role == 'backend':
        return [sys.executable, '-m', 'uvicorn', 'backend.src.voice_gateway.app:app',
                '--host', os.environ.get('VOICE_BIND_HOST') or '0.0.0.0',
                '--port', os.environ.get('VOICE_BIND_PORT') or '8000']
    return [sys.executable, '-m', 'backend.src.voice_gateway.knowledge.semantic',
            *arguments]


def main(argv):
    if argv == ['health']:
        try:
            port = int(os.environ.get('VOICE_BIND_PORT') or '8000')
            with urllib.request.urlopen(f'http://127.0.0.1:{port}/health/ready', timeout=4) as response:
                return 0 if response.status == 200 else 1
        except (OSError, ValueError):
            return 1
    if not argv or argv[0] not in ROLE_KEYS:
        print('Invalid delivery command.', file=sys.stderr)
        return 1
    try:
        role, *arguments = argv
        execute = (role == 'semantic' and len(arguments) == 3
                   and arguments[:2] == ['--execute', '--limit']
                   and arguments[2] in {'1', '2', '3', '4', '5'})
        if arguments and not execute:
            raise ValueError('invalid service arguments')
        env = os.environ.copy()
        for keys in ROLE_KEYS.values():
            for key in keys:
                env.pop(key, None)
        if role == 'backend' or execute:
            env.update(load_credentials(role, SECRET_FILE))
        command = service_command(role, arguments)
        os.execve(command[0], command, env)
    except (OSError, ValueError):
        print('Unable to start production service.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
