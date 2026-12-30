"""Preserve the original recording inside the existing recent-source budget."""
import re


def excerpt(text, query):
    if len(text) <= 3000:
        return text
    terms = set(re.findall(r"\w{3,}", query.casefold()))
    chunks = [text[i:i + 450] for i in range(450, len(text), 450)]

    def relevance(index):
        words = re.findall(r"\w+", chunks[index].casefold())
        return len(terms.intersection(words)), index

    best = sorted(range(len(chunks)), key=relevance, reverse=True)[:5]
    return " […] ".join([text[:450], *(chunks[i] for i in sorted(best))])


def include_recording(context, recording, query, history):
    source, text = recording
    sources = context.get("recent_sources", [])
    original = next((item for item in sources if item["source_id"] == source), {})
    recent = [item for item in sources if item["source_id"] != source]
    context["recent_sources"] = recent
    in_history = any(item["role"] == "user" and item["content"] == text for item in history)
    selected = "" if in_history else excerpt(text, query)
    truncated = not in_history and selected != text
    remaining = 12000 - len(selected)
    while recent and (len(recent) >= 8 or sum(len(s["transcript"]) for s in recent) > remaining):
        recent.pop(0)
        context["recent_sources_truncated"] = True
    if truncated:
        context["recent_sources_truncated"] = True
    recent.insert(0, dict(original, source_id=source, transcript=selected, truncated=truncated, in_history=in_history,
                          original_recording=True))
