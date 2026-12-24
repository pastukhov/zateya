"""Bounded terms for speech recognition from AI-eligible concept pages."""
import os
import re
import stat
from contextlib import ExitStack
from itertools import islice

from .dialog_search import _sequences
from .knowledge.eligibility import ai_excluded


def recognition_terms(vault):
    """Collect individual names across documents, without preserving their order."""
    names = {}
    remaining = 1_000_000
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
    try:
        with ExitStack() as stack:
            folder = None
            for part in (vault, "Затея", "wiki", "concepts"):
                folder = os.open(part, flags, dir_fd=folder)
                stack.callback(os.close, folder)
            with os.scandir(folder) as entries:
                files = sorted(e.name for e in islice(entries, 512)
                               if not e.name.startswith(".") and e.name.endswith(".md"))
            for name in files:
                try:
                    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
                    with os.fdopen(fd, "rb") as stream:
                        info = os.fstat(fd)
                        if not stat.S_ISREG(info.st_mode) or info.st_size > min(remaining, 65536):
                            continue
                        raw = stream.read(info.st_size)
                        remaining -= len(raw)
                        text = raw.decode("utf-8")
                except (OSError, UnicodeError):
                    continue
                if ai_excluded(text) or re.search(r"(?im)^status: *['\"]?(draft|archived|superseded)\b", text):
                    continue
                labels = re.findall(r"(?m)^# (.+)$|\[\[([^]\n]+)\]\]", text)
                phrases = [heading or link.split("|")[-1].split("/")[-1] for heading, link in labels]
                sequences = _sequences([dict(path=name, content=text)])
                candidates = [term for _, _, items, _ in sequences for term in items]
                candidates.extend(phrases)
                words = re.findall(r"(?<!\w)[А-ЯЁA-Z][а-яёА-ЯЁa-zA-Z0-9-]{2,30}(?!\w)", " ".join(candidates))
                for word in list(dict.fromkeys(words))[:12]:
                    names[word] = None
                if len(names) >= 64:
                    break
    except OSError:
        return []
    return sorted(names)[:64]
