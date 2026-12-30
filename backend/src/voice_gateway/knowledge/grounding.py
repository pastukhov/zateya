"""Bounded private repository evidence. No environment or deployment file access."""
import re

# CI checks every key against the repository. Only reviewed literals reach Live.
FACTS = {
    'backend': 'голосовой шлюз (backend)',
    'postgres': 'база данных (postgres)',
    'knowledge-worker': 'обработка знаний (knowledge-worker)',
    'knowledge-semantic': 'голосовой поиск (knowledge-semantic)',
    'knowledge-review': 'фоновый анализ (knowledge-review)',
    'alice-proxy': 'прокси Алисы (alice-proxy)',
    'vector': 'Для поиска Затея использует PostgreSQL с расширением pgvector.',
    'systemd': 'Юнит systemd zateya.service получает образы и запускает Затею через Docker Compose.',
}
HOME = re.compile(r'(?i)\b(?:домашн\w*|наш(?:ем|его|ему|им)?)\s+сервер(?:а|е|у|ом)?\b')
SERVICES = re.compile(r'(?i)\b(?:сервис|контейнер|запущен|работа|разв[её]рнут|крутится|установлен)\w*')
SERVER = re.compile(r'(?i)\bсервер(?:а|е|у|ом)?\b')
PROJECT = re.compile(r'(?i)\bзате[яиею]\b')
STACK = re.compile(r'(?i)\b(?:docker|compose|докер|postgres\w*|pgvector|инфраструктур\w*|systemd)\b')


def infrastructure(question):
    # A vocative wake word alone does not establish a project topic.
    question = re.sub(r"(?i)^\s*затея[,!:]\s*", "", question)
    return bool(HOME.search(question) or
                (SERVER.search(question) and SERVICES.search(question)
                 and re.search(r'(?i)\bу нас\b', question)) or
                (PROJECT.search(question) and (STACK.search(question) or re.search(r"(?i)\b(?:сервис|контейнер)\w*", question)
                                               or SERVER.search(question))))


def ground(result, question, previous):
    """Distinguish a scoped deployment description from a full machine inventory."""
    search = result.setdefault('search', {})
    pages = result['retrieved_pages']
    relevant = infrastructure(question) or bool(
        previous and infrastructure(previous) and result.get('dialog_hints', {}).get('used_prior_search')
        and (SERVICES.search(question) or STACK.search(question)))
    if relevant:
        result['repository'] = inventory()
    if not pages and not relevant:
        search['gap'] = 'incomplete_scan' if search.get('truncated') else 'missing'
    else:
        search['gap'] = 'partial' if relevant else 'sources_found'


def inventory():
    return {
        'scope': 'Справка охватывает только конфигурацию Затеи на домашнем сервере. '
                 'Полный состав хоста и текущее состояние сервисов требуют отдельной проверки.',
        'sources': [
            {'path': 'deploy/compose.production.yml', 'summary': 'Сервисы Затеи — ' +
             ', '.join(value for key, value in FACTS.items() if key not in ('systemd', 'vector')) + '.'},
            {'path': 'deploy/zateya.service', 'summary': FACTS['systemd']},
            {'path': 'docs/architecture.md', 'summary': FACTS['vector']},
        ],
    }


def overview():
    data = inventory()
    return [data['scope'], '', '## Конфигурация Затеи', ''] + [
        f"- {row['summary']} Источник в репозитории Затеи — `{row['path']}`."
        for row in data['sources']]
