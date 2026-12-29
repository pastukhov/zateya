"""Private acceptance runner. Read JSON cases from stdin, print only ranks."""
import argparse
import json
import os
from pathlib import Path
import re
import sys

from ..dialog_search import dialog_search


def measure(pages, expected):
    def rank(quote_only):
        for i, p in enumerate(pages, 1):
            evidence = '\n'.join(x['quote'] for x in p['quotes'])
            if not quote_only:
                evidence += '\n' + p['content']
            if expected and all(re.search(pattern, evidence, re.I) for pattern in expected):
                return i
    return dict(first=rank(False), quoted=rank(True), count=len(pages))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('vault', type=Path)
    parser.add_argument('--semantic', action='store_true', help='also call configured OpenAI ranking')
    args = parser.parse_args()
    modes = {'local': None}
    if args.semantic:
        from ..dialog_vectors import DialogVectors
        modes['semantic'] = DialogVectors(os.environ.pop('ZATEYA_AUDIT_OPENAI_KEY'))
    failures = 0
    for i, case in enumerate(json.load(sys.stdin), 1):
        for name, mode in modes.items():
            pages = dialog_search(args.vault, case['question'], semantic=mode)['retrieved_pages']
            result = measure(pages, case['expected'])
            passed = (not pages if not case['expected'] else
                      (result['quoted'] or 999) <= case.get('limit', 3))
            if not passed:
                failures += 1
            print(json.dumps(dict(case=i, mode=name, passed=passed, **result)), flush=True)
    return int(bool(failures))


if __name__ == '__main__':
    raise SystemExit(main())
