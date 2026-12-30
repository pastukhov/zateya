"""Read-only retrieval with bounded conversation and sequence hints."""
from __future__ import annotations

import re
from difflib import SequenceMatcher

from .knowledge.retrieval import VaultRetrieval, terms

_ARROWS = re.compile(r"\s*(?:→|⟶|->)\s*")
_PRIMARY = re.compile(r"^(?:основн|принят|утвержд|окончательн|согласован|итог)", re.I)
_BOUNDARY = re.compile(
    r"\b(до|после|перед)\s+([^,.!?;:\n]+)", re.I
)
_FOLLOWUP = re.compile(r"\b(?:ним|ней|него|этого|этим|них|там|дальше|далее|неё|тогда|этом|этой)\b", re.I)
_FILLER = set(terms(
    "расскажи расскажите рассказывать подробнее подробней объясни напомни "
    "опиши пожалуйста про расскажешь какие интересного известно ещё далее дальше после"
))


def _entity_terms(text):
    return [word for word in terms(text) if word not in _FILLER]


def _label(text):
    text = re.sub(r"\[\[([^]\n]+)\]\]",
                  lambda match: match[1].split("|")[-1], text)
    text = re.sub(r"\[([^]\n]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"^\s*(?:[-*+] |\d+[.)] |#{1,6} )", "", text)
    return text.strip(" *\t")


def _sequences(pages):
    for page in pages:
        primary = False
        for line in page["content"].splitlines():
            heading = re.match(r"^#{1,6} (.+)", line)
            if heading:
                primary = bool(_PRIMARY.match(heading[1]))
                continue
            if line == "…":
                primary = False
            if not _ARROWS.search(line):
                continue
            stops = [_label(part) for part in _ARROWS.split(line)]
            if len(stops) < 3 or len(stops) > 40 or any(
                not stop or len(stop) > 100 or "…" in stop for stop in stops
            ):
                continue
            yield page["path"], line, stops, primary


def _match_term(question, choices, *, fuzzy):
    """Match an explicitly named term, including inflected ASR forms."""
    query = _entity_terms(question)
    if not query:
        return None
    joined = "".join(query)
    matches = {}
    for name in choices:
        words = _entity_terms(name)
        if not words:
            continue
        key = "".join(words)
        if key == joined or words == query:
            score = 1.0
        elif len(words) > 1 and set(query).issubset(words):
            # A shortened name must still be unambiguous in the sequence.
            score = 0.94
        elif fuzzy and min(len(key), len(joined)) >= 5:
            if abs(len(key) - len(joined)) > 4:
                continue
            score = SequenceMatcher(None, key, joined).ratio()
        else:
            continue
        cutoff = 0.76 if fuzzy else 0.94
        if fuzzy and key[:1] == joined[:1] and key[-3:] == joined[-3:]:
            cutoff = 0.70
        if score >= cutoff:
            previous = matches.get(key)
            if previous is None or score > previous[0]:
                matches[key] = (score, name)
    ranked = sorted(matches.values(), key=lambda item: -item[0])
    if not ranked:
        return None
    if len(ranked) > 1 and ranked[0][0] - ranked[1][0] < 0.05:
        return None
    return ranked[0][1]


def _boundary(question):
    match = _BOUNDARY.search(question)
    if match is None:
        return None
    destination = re.split(r"\b(?:через|потом|затем|далее|и)\b", match[2], maxsplit=1)[0].strip()
    if not destination:
        return None
    return match[1].casefold(), destination


def skip_notes(question):
    return bool(re.search(
        r"(?i)\b(?:без (?:поиска в )?(?:моих )?замет(?:ок|ках)|"
        r"не (?:ищи|смотри|заглядывай) в (?:моих )?заметк(?:ах|и|е|у)|"
        r"не используй (?:мои )?заметки)\b", " ".join(question.split())))


def known_boundary(question, vocabulary):
    """A named limit from personal terminology can disambiguate a short request."""
    boundary = _boundary(question)
    return bool(boundary and not skip_notes(question)
                and _match_term(boundary[1], vocabulary, fuzzy=False))


def _sequence_hints(question, pages):
    boundary = _boundary(question)
    if not boundary:
        return []
    direction, named = boundary
    hints = []
    for path, source, stops, primary in _sequences(pages):
        stop = _match_term(named, stops, fuzzy=True)
        if stop is None:
            continue
        for index, name in enumerate(stops):
            if name != stop:
                continue
            before, after = stops[:index], stops[index + 1:]
            hint = {
                "path": path, "source": source, "boundary": stop,
                "before": before, "after": after, "primary": primary,
            }
            hint["direction"] = direction
            if direction == "до":
                hint["requested_segment"] = [*before, stop]
            elif direction == "после":
                hint["requested_segment"] = after
            else:
                hint["requested_segment"] = before
            hints.append(hint)
    primary_hints = [hint for hint in hints if hint["primary"]]
    return (primary_hints or hints)[:4]


def dialog_search(vault, question, prior_search=None, *, semantic=None, rerank=True):
    """Use only the current permitted vault corpus, including contextual queries.

    History is a hint, not evidence: previous paths and names are resolved
    again through VaultRetrieval. Explicit new topics do not inherit old terms.
    """
    reader = VaultRetrieval(
        vault, respect_ai_review=True, prioritize_zateya=True, max_scan_seconds=6.0,
        max_context_chars=6000, max_results=5,
    )
    # A return explicitly skips the immediately preceding topic. The semantic
    # query already resolves the requested earlier subject from dialogue history.
    if re.search(r"(?i)\b(?:верн[её]мся|возвращаясь|вернись|перейд[её]м|сменим тему)\b", question):
        prior_search = None
    prior = prior_search or {}
    prior_question = prior.get("question", "")
    continuation = bool(prior_question and (
        _FOLLOWUP.search(question) or not _entity_terms(question)
    ))
    resolved = None
    use_prior = False

    def refine(query, pages):
        nonlocal resolved, use_prior
        # A previous mention can correct a name without making the previous
        # page the answer to a new question about that name.
        choices = [page["title"] for page in pages]
        choices.extend(label for _, _, items, _ in _sequences(pages) for label in items)
        resolved = _match_term(query.split(". ", 1)[0], choices, fuzzy=True)
        from .knowledge.current_evidence import anchors
        follow = anchors(query)
        # Secondary hits can share a generic term with a completely new subject.
        # Only the previous leader and its direct citations establish continuity.
        leader = next((p for p in pages if p["path"] in prior.get("paths", [])[:1]), None)
        linked = False
        if leader and follow and re.match(r"(?i)^а\s", query.strip()):
            text = leader["content"][:4000]
            targets = {link.split("|", 1)[0].split("#", 1)[0].strip().removesuffix(".md")
                       for link in re.findall(r"\[\[([^\]\n]+)\]\]", text)}
            linked = follow <= anchors(text) or any(
                p["path"].removesuffix(".md") in targets and follow <= anchors(p["content"][:4000])
                for p in pages)
        use_prior = continuation or bool(linked)
        if use_prior and not pages:
            query += ". " + prior_question[:500]
        if resolved:
            query += " " + resolved
        return query, prior if use_prior else None

    result = reader.search(question, prior_search, refine=refine, semantic=semantic)
    pages = result["retrieved_pages"]
    choose = getattr(semantic, "choose", None)
    if rerank and len(pages) > 1 and callable(choose):
        selected = choose(question, prior_question if use_prior else "", pages)
        if type(selected) is int and 1 < selected <= len(pages):
            pages.insert(0, pages.pop(selected - 1))
    result["dialog_hints"] = {
        "used_prior_search": use_prior,
        "resolved_term": resolved,
        "sequences": _sequence_hints(question, result["retrieved_pages"]),
    }
    return result
