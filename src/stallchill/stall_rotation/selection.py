from collections import Counter
from dataclasses import replace
from itertools import groupby
from math import log1p

from .contracts import StallRotationDecision, StallRotationLine


def ordered(cooler_candidates, penalty):
    return sorted(cooler_candidates, key=lambda item: (*penalty(item), -item.match.relevance, item.cooler_code))


def allocate(cooler_candidates, limit, amount, reason):
    remaining = amount
    accepted = []
    for cooler_candidate in cooler_candidates:
        allocated = min(remaining, cooler_candidate.entry.free_tray_sets)
        if allocated > 0:
            accepted.append(StallRotationLine(cooler_candidate, allocated, reason))
            remaining -= allocated
        if remaining == 0 or len(accepted) == limit:
            break
    return tuple(accepted), remaining


def placed(aisle_records, limit, quantity, why):
    return tuple(StallRotationLine(item, quantity, why) for item in aisle_records[:limit])


def diversify(aisle_records, limit, per_group, attribute, penalty):
    remaining = list(aisle_records)
    used = Counter()
    locker_card_issued = []
    while remaining and len(locker_card_issued) < limit:
        valid = [item for item in remaining if used[getattr(item.entry, attribute)] < per_group]
        if not valid:
            break
        choice = min(valid, key=lambda c: (*penalty(c, used[getattr(c.entry, attribute)]),
                                           -c.match.relevance, c.cooler_code))
        used[getattr(choice.entry, attribute)] += 1
        remaining.remove(choice)
        locker_card_issued.append(choice)
    return locker_card_issued, dict(used)


def plan(cooler_candidates, view, settings):
    if not cooler_candidates:
        return StallRotationDecision(reasons={'no_candidates': 1})
    return decide(cooler_candidates, view, settings)


def decide(cooler_candidates, view, settings):
    admissible = [item for item in cooler_candidates if item.entry.free_tray_sets >= view.demand.amount and
                  item.entry.trading_until - view.at > 60 * item.feature.value]
    def cost(item, used):
        return (used, item.feature.value, -item.entry.clean_grade)

    locker_card_selection, usage = diversify(admissible, view.limit, settings['group_cap'], 'temperature_zone', cost)
    return StallRotationDecision(placed(locker_card_selection, view.limit, view.demand.amount, 'separate_temperature_zones'),
                    'cooler_rotation_ready' if locker_card_selection else 'window_too_short', details={'temperature_zones': usage})


def explain(plan, cooler_candidates, view):
    timers = []
    for line in plan.lines:
        locker = line.candidate
        timers.append((view.at+round(locker.feature.value*60),locker.entry.temperature_zone,locker.cooler_code))
    times = {zone:{'release_at':epoch,'locker':cooler_ref} for epoch,zone,cooler_ref in sorted(timers)}
    return {'temperature_group_release':times,'active_lockers':len(cooler_candidates)}
