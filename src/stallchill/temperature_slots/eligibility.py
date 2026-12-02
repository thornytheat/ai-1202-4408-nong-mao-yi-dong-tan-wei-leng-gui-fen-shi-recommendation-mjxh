from collections import Counter, defaultdict

from ..chill_request.contracts import fold


def active_policy(gates, at, keeper):
    suspended = defaultdict(list)
    audience = {'public'}
    for gate in gates:
        if not gate.trading_from <= at < gate.trading_until:
            continue
        if gate.kind == 'allow':
            keeper_principal, role = gate.subject.split(':', 1)
            if keeper_principal == keeper:
                audience.add(role)
        else:
            suspended[(gate.selector, gate.subject)].append(gate.reason)
    return audience, suspended


def blocked(cooler, policies):
    # Item-level documentation wins over location-wide restrictions in explanations.
    for cooler_name in ('identifier', 'source', 'district', 'category'):
        cooler_hits = policies.get((cooler_name, getattr(cooler, {'identifier': 'cooler_code', 'district': 'trading_sector', 'category': 'temperature_zone'}.get(cooler_name, cooler_name))))
        if cooler_hits:
            return sorted(cooler_hits)[0]
    return None


def prefilter(cooler_entries, gates, market_shift_terms, market_shift_demand, at, settings):
    audiences, holds = active_policy(gates, at, market_shift_demand.actor)
    reviewable = (item for item in cooler_entries if audiences & set(item.operator_groups))
    results = []
    denied = Counter()
    checks = (lambda cooler: blocked(cooler, holds),
              lambda cooler: structural_reason(cooler,market_shift_demand,market_shift_terms,at),
              lambda cooler: domain_reason(cooler,market_shift_demand,settings))
    for cooler_record in reviewable:
        for validation in checks:
            code = validation(cooler_record)
            if code:
                denied[code] += 1
                break
        else:
            results.append(cooler_record)
    return tuple(results), dict(sorted(denied.items()))


def structural_reason(cooler, market_shift_demand, market_shift_terms, at):
    if not cooler.trading_from <= at < cooler.trading_until:
        return 'window_closed'
    if market_shift_demand.trading_sector and cooler.trading_sector != market_shift_demand.trading_sector:
        return 'district_mismatch'
    if market_shift_demand.temperature_zone and cooler.temperature_zone != market_shift_demand.temperature_zone:
        return 'category_mismatch'
    if cooler.free_tray_sets <= 0:
        return 'no_capacity'
    source = fold(' '.join((cooler.cooler_code, cooler.locker_caption, cooler.handling_notes, *cooler.temperature_markers)))
    if market_shift_terms.anchors and not all(anchor in source for anchor in market_shift_terms.anchors):
        return 'wrong_model'
    if any(term in source for term in market_shift_terms.excluded):
        return 'excluded_phrase'
    return None


def domain_reason(cooler, market_shift_demand, settings):
    if 'sanitation' in cooler.sanitation_flags:
        return 'cooler_cleaning'
    minimum_trays = max(market_shift_demand.amount, market_shift_demand.isolated_trays or 1)
    if cooler.isolated_trays < minimum_trays:
        return 'not_enough_independent_trays'
    return None
