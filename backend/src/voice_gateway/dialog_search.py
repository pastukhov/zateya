"""Read-only retrieval with bounded conversation and route hints."""
from __future__ import annotations

import re
from difflib import SequenceMatcher

from .knowledge.retrieval import VaultRetrieval, terms

_ARROWS = re.compile(r"\s*(?:→|⟶|->)\s*")
_PRIMARY_ROUTE = re.compile(r"^(?:основной|принятый|утверждённый|утвержденный|окончательный) маршрут", re.I)
_ROUTE = re.compile(r"маршрут|\bпуть\b|дорог[ауеи]|доеха|добрат", re.I)
_BOUNDARY = re.compile(
    r"\b(до|после|от|из)\s+([^,.!?;:\n]+)", re.I
)
_FOLLOWUP = re.compile(r"\b(?:там|дальше|далее|него|неё|них|тогда|этом|этой)\b", re.I)
_FILLER = set(terms(
    "расскажи расскажите рассказывать рассказывать подробнее подробней "
    "объясни напомни опиши пожалуйста про расскажи город место маршрут "
    "поездка путь дорога расскажешь пункт остановка какие города "
    "интересного известно ещё далее дальше после"
))


def _entity_terms(text):
    return [word for word in terms(text) if word not in _FILLER]


def _label(text):
    text = re.sub(r"\[\[([^]\n]+)\]\]",
                  lambda match: match[1].split("|")[-1], text)
    text = re.sub(r"\[([^]\n]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"^\s*(?:[-*+] |\d+[.)] |#{1,6} )", "", text)
    return text.strip(" *\t")


def _routes(pages):
    for page in pages:
        primary = False
        for line in page["content"].splitlines():
            heading = re.match(r"^#{1,6} (.+)", line)
            if heading:
                primary = bool(_PRIMARY_ROUTE.match(heading[1]))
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


def _match_location(question, choices, *, fuzzy):
    """Match an explicitly named location, including inflected ASR forms."""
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
            # A shortened name must still be unambiguous in the route.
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


def _route_boundary(question):
    match = _BOUNDARY.search(question)
    if match is None:
        return None
    destination = re.split(r"\b(?:через|потом|затем|далее|и)\b", match[2], maxsplit=1)[0].strip()
    if not destination:
        return None
    return match[1].casefold(), destination


def _route_hints(question, pages, *, route_requested, location=None):
    if not route_requested and not location:
        return []
    boundary = _route_boundary(question) if route_requested else None
    hints = []
    for path, source, stops, primary in _routes(pages):
        named = boundary[1] if boundary else location
        if not named:
            continue
        stop = _match_location(named, stops, fuzzy=True)
        if stop is None:
            continue
        for index, name in enumerate(stops):
            if name != stop:
                continue
            before, after = stops[:index], stops[index + 1:]
            hint = {
                "path": path, "source": source, "boundary": stop,
                "before": before, "after": after, "primary_route": primary,
            }
            if boundary:
                direction = boundary[0]
                hint["direction"] = direction
                if direction == "до":
                    hint["requested_segment"] = [*before, stop]
                elif direction == "после":
                    hint["requested_segment"] = after
                else:
                    hint["requested_segment"] = [stop, *after]
            hints.append(hint)
    primary_hints = [hint for hint in hints if hint["primary_route"]]
    return (primary_hints or hints)[:4]


def dialog_search(vault, question, prior_search=None):
    """Use only the current permitted vault corpus, including contextual queries.

    History is a hint, not evidence: previous paths and names are resolved
    again through VaultRetrieval. Explicit new topics do not inherit old terms.
    """
    reader = VaultRetrieval(
        vault, exclude_private=True, prioritize_zateya=True, max_scan_seconds=6.0
    )
    prior = prior_search or {}
    prior_question = prior.get("question", "")
    prior_route = bool(_ROUTE.search(prior_question))
    route_requested = bool(_ROUTE.search(question))
    entity = _entity_terms(question)
    continuation = bool(prior_question and (
        not entity or (_FOLLOWUP.search(question) and len(entity) <= 1)
    ))

    location = None
    use_prior = False

    def refine(query, pages):
        nonlocal location, use_prior, route_requested
        choices = [stop for _, _, stops, _primary in _routes(pages) for stop in stops]
        if choices:
            location = _match_location(query, choices, fuzzy=True)
        use_prior = bool(pages and (continuation or location is not None))
        if use_prior and prior_route and _route_boundary(query):
            route_requested = True
        if location:
            query += " " + location
        if continuation and use_prior:
            query += " " + prior_question
        if route_requested or (location and use_prior and prior_route):
            # The main route heading and accepted decisions outrank draft variants.
            query += " основной маршрут"
        return query, prior if use_prior else None

    result = reader.search(question, prior_search, refine=refine)
    if location is None and not route_requested:
        # A standalone destination question can be located on a retrieved route.
        choices = [stop for _, _, stops, _primary in _routes(result["retrieved_pages"]) for stop in stops]
        location = _match_location(question, choices, fuzzy=False)
    result["dialog_hints"] = {
        "used_prior_search": use_prior,
        "resolved_location": location,
        "route_segments": _route_hints(
            question, result["retrieved_pages"],
            route_requested=route_requested, location=location,
        ),
    }
    return result
