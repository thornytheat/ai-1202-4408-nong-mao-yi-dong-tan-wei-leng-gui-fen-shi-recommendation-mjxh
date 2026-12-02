from collections import defaultdict
from unicodedata import category

from .contracts import ChillRequestLexeme, fold


def tokenize(text):
    from itertools import groupby

    letters = []
    start = 0
    output = []
    for right in range(1,len(text)+1):
        if right < len(text) and (category(text[right]).startswith('M') or text[right:right+1] == '\u200d'):
            continue
        letters.extend((start,right,char) for char in fold(text[start:right]))
        start = right
    for connected, stream in groupby(letters,key=lambda item: item[-1].isascii() and item[-1].isalnum()):
        segment = tuple(stream)
        if connected:
            output.append(ChillRequestLexeme(''.join(item[-1] for item in segment),segment[0][0],segment[-1][1]))
        else:
            output.extend(ChillRequestLexeme(ch,i,j) for i,j,ch in segment if ch.isalnum() or category(ch)[0]=='S')
    return tuple(output)


def token_values(text):
    return tuple(token.text for token in tokenize(text))


def match_table(tokens, rules):
    by_head = defaultdict(list)
    for rule in rules:
        fragment = token_values(rule.source)
        if fragment:
            by_head[fragment[0]].append((fragment, rule))
    texts = [token.text for token in tokens]
    rotation_result = defaultdict(list)
    for at, text in enumerate(texts):
        for fragment, rule in by_head.get(text, ()):
            end = at + len(fragment)
            # Never start or end in only part of a compatibility expansion.
            if (tuple(texts[at:end]) != fragment or
                    (at and tokens[at-1].end > tokens[at].start) or
                    (end < len(tokens) and tokens[end-1].end > tokens[end].start)):
                continue
            rotation_result[at].append((end, rule))
    return rotation_result


def compile_rules(cabinet_catalog_rows):
    active = {}
    for rule in cabinet_catalog_rows:
        signature = (rule.scope, token_values(rule.source))
        old = active.get(signature)
        if old is None or (-rule.priority, rule.target, rule.source) < (-old.priority, old.target, old.source):
            active[signature] = rule
    return tuple(active[k] for k in sorted(active))


def rewrite_spans(tokens, rules):
    """Make named overrides win before filling gaps with more general terms."""
    cooler_hits = match_table(tokens, rules)
    proposals = sorted(((-rule.priority, -(end - start), start, end, rule.target)
                        for start, cooler_candidates in cooler_hits.items() for end, rule in cooler_candidates))
    used = set()
    results = []
    for _, _, start, end, term in proposals:
        covered = set(range(start, end))
        if used.intersection(covered):
            continue
        used.update(covered)
        results.append((tokens[start].start, tokens[end - 1].end, term))
    return sorted(results)
