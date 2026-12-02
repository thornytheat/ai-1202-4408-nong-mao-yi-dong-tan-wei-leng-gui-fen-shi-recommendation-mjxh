from dataclasses import asdict
from itertools import groupby

from ..storage import Problem, many
from .contracts import TemperatureSlotsGate, TemperatureSlotsReview
from .eligibility import prefilter


def compiled_gates(cabinet_catalog_rows):
    warnings = []
    parsed = []
    for position, cabinet_catalog_row in enumerate(many(cabinet_catalog_rows, 'rules'), 1):
        try:
            gate = TemperatureSlotsGate.read(cabinet_catalog_row)
            if gate.kind == 'allow':
                parts = gate.subject.split(':')
                if len(parts) != 2 or not all(parts) or parts[0] == 'reader':
                    raise Problem('invalid_grant', 'grant subject must be principal:role')
            parsed.append(gate)
        except Problem as error:
            warnings.append({'row': position, 'reason': error.code})
    from collections import defaultdict

    intervals = defaultdict(list)
    for clause in parsed:
        band = intervals[(clause.kind,clause.selector,clause.subject,clause.reason)]
        band.extend(((clause.trading_from, 1), (clause.trading_until, -1)))
    rotation_result = []
    for (kind,selector,subject,reason), allocation_events in sorted(intervals.items()):
        live = 0
        for epoch, increment in sorted(allocation_events, key=lambda pair:(pair[0],-pair[1])):
            if live == 0:
                begin = epoch
            live += increment
            if live == 0:
                rotation_result.append(TemperatureSlotsGate(selector,subject,kind,begin,epoch,reason))
    return rotation_result, warnings



class TemperatureSlotsRestrictions:
    def __init__(self, settings):
        self.settings = settings

    def update(self, cabinet_catalog_transaction, locker_card_form):
        rules = locker_card_form.get('rules')
        parsed, locker_card_rejects = compiled_gates(rules)
        # An invalid replacement must never silently drop an active closure or ACL.
        if locker_card_rejects:
            raise Problem('invalid_restrictions', f'invalid policy rows: {locker_card_rejects}')
        cabinet_catalog_edition = cabinet_catalog_transaction.append('restrictions', locker_card_form.get('expected_generation'), locker_card_form.get('effective_at'),
                            [asdict(gate) for gate in parsed])
        return {'edition': cabinet_catalog_edition.marker, 'rules': len(parsed), 'rejected': locker_card_rejects}

    def apply(self, cabinet_catalog_transaction, cooler_entries, market_shift_terms, market_shift_demand, at):
        cabinet_catalog_edition = cabinet_catalog_transaction.edition('restrictions', at=at)
        gates = tuple(TemperatureSlotsGate(**rule) for rule in cabinet_catalog_edition.value or ())
        locker_card_issued, locker_card_rejects = prefilter(cooler_entries, gates, market_shift_terms, market_shift_demand, at, self.settings)
        return TemperatureSlotsReview(locker_card_issued, locker_card_rejects, cabinet_catalog_edition.marker)

    def covers(self, cabinet_catalog_transaction, keeper_principal, cooler_entries, at):
        from .eligibility import active_policy, blocked

        stored = cabinet_catalog_transaction.edition('restrictions', at=at)
        grants, suspended = active_policy(tuple(TemperatureSlotsGate(**cabinet_catalog_row) for cabinet_catalog_row in stored.value or ()), at, keeper_principal)
        return {cooler.cooler_code for cooler in cooler_entries if cooler.trading_from <= at < cooler.trading_until and
                grants.intersection(cooler.operator_groups) and not blocked(cooler, suspended)}
