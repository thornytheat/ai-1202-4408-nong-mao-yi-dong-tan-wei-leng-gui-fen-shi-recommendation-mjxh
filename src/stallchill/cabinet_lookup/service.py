from ..storage import fingerprint
from .contracts import CabinetLookupMatch, CabinetLookupRetrieval
from .matching import channel_counts, fractions, fused, hit_spans, inspect, lexical, prepared, secondary


class CabinetLookupFinder:
    def __init__(self, settings):
        self.settings = settings

    def search(self, market_shift_terms, cooler_entries, versions):
        # The key describes the filtered index, not any hidden documents or other requests.
        cue = tuple(dict.fromkeys((*market_shift_terms.terms, *market_shift_terms.context_terms)))
        support = [cooler.cooler_code for cooler in cooler_entries]
        context = fingerprint({'query': cue, 'index_inputs': versions, 'eligible': sorted(support)})
        if not cooler_entries:
            return CabinetLookupRetrieval((), context, {}, 'all_candidates_filtered')
        postings, lengths = prepared(tuple(cooler_entries), fingerprint(versions))
        phrase = lexical(postings, lengths, cue)
        extra = secondary(market_shift_terms, cooler_entries, cue)
        head = self.settings['per_channel']
        channels = {'terms': phrase, 'phrase_chain': extra}
        if market_shift_terms.context_terms and not set(market_shift_terms.context_terms) <= set(market_shift_terms.terms):
            channels['prior_turn'] = lexical(postings, lengths, market_shift_terms.context_terms)
        return self.combine(channels, set(support), (postings,lengths), cue, context, head, market_shift_terms, cooler_entries)

    def combine(self, channels, tray_space_permitted, index, cue, context, head, market_shift_terms, cooler_entries):
        cabinet_catalog_rows = fused(channels, tray_space_permitted, self.settings['rrf_floor'], head)
        portion = fractions(index[0], cue, cabinet_catalog_rows)
        picks = []
        for cooler_reference, values in cabinet_catalog_rows.items():
            relevance = sum(values[channel] * self.settings['weights'].get(channel, 1.0) for channel in values)
            picks.append(CabinetLookupMatch(cooler_reference, tuple(sorted(values.items())), relevance, portion.get(cooler_reference, 0.0)))
        picks.sort(key=lambda item: (-item.relevance, -item.coverage, item.cooler_code))
        locker_card_issued = tuple(picks[:self.settings['candidate_limit']])
        counts = channel_counts(cabinet_catalog_rows, channels)
        return CabinetLookupRetrieval(locker_card_issued, context, counts, None if locker_card_issued else 'no_relevant_terms',
                         inspect(market_shift_terms,index,locker_card_issued,cooler_entries) | {'title_matches':hit_spans(cooler_entries,locker_card_issued,cue)})
