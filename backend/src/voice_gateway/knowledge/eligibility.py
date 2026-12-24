"""Site visibility is independent of permission for personal AI tools."""
import re

import yaml


def ai_excluded(text):
    if not text.lstrip('\ufeff').startswith('---'):
        return False
    front = re.split(r'(?m)^---[ \t]*\r?$', text.lstrip('\ufeff'), maxsplit=2)
    if len(front) != 3 or len(front[1]) > 8192:
        return True
    try:
        header = front[1].replace('<!-- site-private:start -->', '').replace('<!-- site-private:end -->', '')
        fields = yaml.compose(header, Loader=yaml.SafeLoader)
    except (yaml.YAMLError, RecursionError):
        return True
    if fields is None:
        return False
    if not isinstance(fields, yaml.MappingNode):
        return True
    for key, value in fields.value:
        if not isinstance(key, yaml.ScalarNode) or key.value == '<<':
            return True
        field = key.value.lower()
        if field == 'ai_review':
            if not isinstance(value, yaml.ScalarNode):
                return True
            allowed = ('true', 'on', 'yes', '1')
            if value.value.strip().lower() not in allowed:
                return True
    return False
