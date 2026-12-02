from math import isfinite

from ..storage import Problem
from .contracts import StallRotationCandidate, StallRotationDecisionInput
from .selection import explain, plan


class StallRotationDeskDecision:
    def __init__(self, settings):
        self.settings = settings

    def choose(self, cooler_entries, cooler_hits, circulation_signals, inquiry, market_shift_demand, market_shift, at, allocation_events, control=None):
        by_identifier = {cooler.cooler_code: cooler for cooler in cooler_entries}
        cooler_candidates = []
        for match in cooler_hits:
            item = by_identifier.get(match.cooler_code)
            circulation_feature = circulation_signals.get(match.cooler_code)
            if item is None or circulation_feature is None:
                raise Problem('candidate_context_changed', 'inconsistent catalog, retrieval or feature input', 409)
            cooler_candidates.append(StallRotationCandidate(item, match, circulation_feature))
        environment = StallRotationDecisionInput(inquiry, market_shift_demand, at, market_shift['limit'], market_shift['subject'],
                                    market_shift['request_id'], tuple(allocation_events), control or {})
        locker_card_selection = plan(tuple(cooler_candidates), environment, self.settings)
        self.validate(locker_card_selection, by_identifier, environment)
        locker_card_selection.details['allocation_notes'] = explain(locker_card_selection, cooler_candidates, environment)
        return locker_card_selection

    def validate(self, plan_result, indexed, market_shift):
        lines = plan_result.lines
        cooler_refs = tuple(item.candidate.cooler_code for item in lines)
        if len(set(cooler_refs)) != len(lines) or len(lines) > market_shift.limit:
            raise Problem('invalid_selection_count','candidate count outside limit',409)
        quantity = {item.candidate.cooler_code:item.quantity for item in lines}
        if any(not 1 <= amount <= indexed[cooler_ref].free_tray_sets for cooler_ref,amount in quantity.items()) or any(
                not isfinite(pick.candidate.feature.value) for pick in lines):
            raise Problem('invalid_selection_quantity','out-of-range forecast or quantity',409)
        if self.settings.get('collective_amount') and sum(quantity.values()) > market_shift.demand.amount:
            raise Problem('invalid_selection_quantity','requested total exceeded',409)
        self.verify_evidence(plan_result,indexed)

    def verify_evidence(self, plan_result, indexed):
        identifiers = [line.candidate.cooler_code for line in plan_result.lines]
        if not self.settings['citations']:
            return
        source_ids = []
        for span in plan_result.details.get('citations', ()):
            cooler_ref = span['identifier']
            cooler = indexed.get(cooler_ref)
            if cooler is None or cooler.handling_notes[span['start']:span['end']] != span['quote']:
                raise Problem('citation_changed', 'citation no longer maps to its exact source', 409)
            source_ids.append(cooler_ref)
        if source_ids != identifiers:
            raise Problem('citation_missing', 'every answer must have the matching source span', 409)
