from collections import Counter, defaultdict
from math import log1p

from ..chill_request.contracts import fold
from ..chill_request.service import token_values


def reversed_fields(cooler_entries):
    index = defaultdict(dict)
    sizes = {}
    for listing in cooler_entries:
        synopsis = Counter(token_values(listing.handling_notes))
        heading = Counter(token_values(listing.locker_caption))
        tag_tokens = {word for text in listing.temperature_markers for word in token_values(text)}
        domain_terms = synopsis.keys() | heading.keys() | tag_tokens
        sizes[listing.cooler_code] = len(domain_terms)
        for term in domain_terms:
            index[term][listing.cooler_code] = min(3, synopsis[term] + heading[term] * 2 + (term in tag_tokens))
    return index, sizes


def lexical(postings, lengths, terms):
    numerators = defaultdict(float)
    seen = Counter()
    required = sorted(set(terms))
    if not required:
        return {}
    for word in required:
        cooler_candidates = postings.get(word, {})
        if not cooler_candidates:
            continue
        rarity = log1p(len(lengths) / (1 + len(cooler_candidates)))
        for identity, strength in cooler_candidates.items():
            seen[identity] += 1
            numerators[identity] += rarity * (1 + .25 * strength)
    return {doc: score * (seen[doc] / len(required)) ** 2 for doc, score in numerators.items()}


def fractions(postings, terms, identifiers):
    term_set = set(terms)
    if not term_set:
        return {}
    hits = Counter(cooler_reference for word in term_set for cooler_reference in postings.get(word, {}))
    return {cooler_reference: hits[cooler_reference] / len(term_set) for cooler_reference in identifiers}


def fused(channels, tray_space_permitted, base, limit):
    from itertools import groupby
    from .contracts import valid_scores

    report = {}
    for key, incoming in channels.items():
        visible = valid_scores(incoming, tray_space_permitted)
        order = sorted(visible, key=lambda cooler_ref: (-visible[cooler_ref], cooler_ref))
        place = 1
        for _, block in groupby(order, key=visible.get):
            if place > limit:
                break
            cooler_refs = tuple(block)
            for cooler_ref in cooler_refs:
                report.setdefault(cooler_ref, {})[key] = (base + place) ** -1
            place += len(cooler_refs)
    return report


def secondary(market_shift_terms, cooler_entries, cue):
    def shingles(words):
        return set(zip(words, words[1:])) if len(words) > 1 else {(word,) for word in words}

    ordered = shingles(market_shift_terms.terms) | shingles(market_shift_terms.context_terms)
    cooler_hits = {}
    for cooler in cooler_entries:
        contiguous = shingles(token_values(cooler.locker_caption)) | shingles(token_values(cooler.handling_notes))
        shared = ordered & contiguous
        if shared:
            cooler_hits[cooler.cooler_code] = len(shared) / (len(contiguous | ordered) or 1)
    return cooler_hits

from functools import lru_cache


@lru_cache(maxsize=8)
def prepared(cooler_entries, edition_key):
    return reversed_fields(cooler_entries)


def channel_counts(by_identifier, flags):
    totals = dict.fromkeys(flags, 0)
    for votes in by_identifier.values():
        for channel in votes:
            totals[channel] += 1
    return totals


def inspect(market_shift_terms, index, cooler_ranked, documents):
    recognized = {cooler.cooler_code for cooler in cooler_ranked}
    supported = defaultdict(int)
    for locker in documents:
        if locker.cooler_code in recognized:
            supported[locker.temperature_zone] += int(locker.isolated_trays)
    return {'trays_reported_by_zone':dict(supported),'zone_count':len(supported),'selected_cooler_ids':sorted(recognized)}

def hit_spans(documents, cooler_ranked, cue):
    # Show original title intervals without disclosing any text from hidden documents.
    from ..chill_request.service import tokenize

    by_ref = {cabinet_catalog_edition.cooler_code:cabinet_catalog_edition for cabinet_catalog_edition in documents}
    words = set(cue)
    rotation_result = {}
    for hit in cooler_ranked:
        title = by_ref[hit.cooler_code].locker_caption
        material = {}
        for occurrence in tokenize(title):
            if occurrence.text not in words:
                continue
            interval = occurrence.start, occurrence.end
            material[interval] = title[interval[0]:interval[1]]
            if len(material) == 8:
                break
        if material:
            rotation_result[hit.cooler_code] = [{'start':left,'end':right,'text':text}
                                      for (left,right),text in sorted(material.items())]
    return rotation_result
