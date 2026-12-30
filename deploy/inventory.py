"""Validate the closed set of repository claims at build time. Never emit input values."""


def select(compose, unit, docs):
    services = compose['services']
    result = set()
    for name in ('backend', 'postgres', 'knowledge-worker', 'knowledge-review',
                 'knowledge-semantic', 'alice-proxy'):
        if name in services:
            result.add(name)
    if 'postgres' in result and 'PostgreSQL + pgvector' in docs:
        result.add('vector')
    if all(f'ExecStart=/usr/bin/docker compose -p zateya -f compose.yml {cmd}' in unit
           for cmd in ('pull', 'up -d --no-build --wait')):
        result.add('systemd')
    return result
