from collections import Counter, defaultdict
from dataclasses import asdict

from ..storage import Problem, many
from .contracts import CURRENT, LEGACY, TurnaroundFeedFeature, TurnaroundFeedObservation


def reconcile(existing, supplied):
    catalogue = {}
    historical = {}
    broken = set()
    locker_card_rejects = {}
    positions = defaultdict(list)
    for content in existing:
        circulation_sample = TurnaroundFeedObservation(**content)
        historical[circulation_sample.unique_key] = circulation_sample
    for line, content in enumerate(many(supplied, 'rows'), 1):
        try:
            item = TurnaroundFeedObservation.read(content)
        except Problem as error:
            locker_card_rejects[line] = error.code
            continue
        cooler_ref = item.unique_key
        positions[cooler_ref].append(line)
        original = historical.get(cooler_ref, catalogue.get(cooler_ref))
        if original is None:
            catalogue[cooler_ref] = item
        elif original != item:
            broken.add(cooler_ref)
    reject = {position:'conflicting_observation' for code in broken for position in positions[code]}
    for cooler_ref in broken:
        catalogue.pop(cooler_ref, None)
    complete = historical | catalogue
    return [asdict(complete[identity]) for identity in sorted(complete)], [
        {'row':num,'reason':msg} for num,msg in sorted((reject|locker_card_rejects).items())]


def normalized(cabinet_catalog_row, settings):
    if cabinet_catalog_row.schema == 2 and cabinet_catalog_row.unit == CURRENT:
        circulation_value = cabinet_catalog_row.value
    elif cabinet_catalog_row.schema == 1 and cabinet_catalog_row.unit == LEGACY:
        circulation_value = cabinet_catalog_row.value * settings['legacy_factor']
    else:
        return None
    if not 0 <= circulation_value <= settings['signal_max']:
        return None
    return round(circulation_value, 8)


def select(cabinet_catalog_history, at, circulation_baseline, settings):
    fresh_count = 0
    known_count = 0
    published = []
    for signal in cabinet_catalog_history:
        if max(signal.sampled, signal.received) > at:
            continue
        known_count += 1
        if signal.sampled + settings['feature_ttl'] <= at:
            continue
        fresh_count += 1
        converted = normalized(signal, settings)
        if converted is not None:
            published.append((signal, converted))
    if published:
        return live_feature(published, at, settings)
    code = 'no_observation_as_of'
    if known_count:
        code = 'incompatible_schema' if fresh_count else 'expired_observation'
    return TurnaroundFeedFeature(circulation_baseline, 'baseline', None, code)


def live_feature(usable, at, settings):
    by_origin = {}
    for circulation_sample, circulation_value in sorted(usable, key=lambda cooler_record: (cooler_record[0].sampled, cooler_record[0].received, cooler_record[0].schema)):
        by_origin[circulation_sample.origin] = (circulation_sample, circulation_value)
    ordered = sorted(by_origin.values(), key=lambda item: item[1])
    cabinet_catalog_row, amount = ordered[max(0, (len(ordered) * settings['quantile_pct'] + 99) // 100 - 1)]
    return TurnaroundFeedFeature(amount, 'quantile', at - cabinet_catalog_row.sampled, None, ((cabinet_catalog_row.origin, cabinet_catalog_row.sampled),))


def partition_observations(cabinet_catalog_version, requested):
    """Bridge one edition to the current possible items and drop all unrelated histories."""
    cooler_candidates = {cooler.cooler_code: [] for cooler in requested}
    for snapshot in cabinet_catalog_version.value or ():
        cooler_ref = snapshot['cooler_code']
        if cooler_ref in cooler_candidates:
            cooler_candidates[cooler_ref].append(TurnaroundFeedObservation(**snapshot))
    return cooler_candidates


def selection_counts(circulation_signals):
    active = {key: circulation_feature for key, circulation_feature in circulation_signals.items() if circulation_feature.reason is None}
    unavailable = [key for key in sorted(circulation_signals) if key not in active]
    report = {'manual_temperature_check': unavailable}
    report['cooldown_minutes'] = {cooler_ref: item.value for cooler_ref, item in sorted(active.items())}
    urgent = sum(circulation_value.value < 10 for circulation_value in active.values())
    spare = sum(circulation_value.value >= 10 for circulation_value in active.values())
    report['quick_access_fraction'] = round(urgent / (urgent+spare),3) if urgent+spare else None
    report['time_buckets'] = {'less_than_ten_minutes':urgent,'ten_minutes_or_more':spare}
    report['observations_requiring_retake'] = [cooler_ref for cooler_ref,item in sorted(active.items()) if item.age and item.age>360]
    return report


def freshness(circulation_signals, horizon):
    updated = []
    near_expiry = []
    unsampled = []
    for reference, measurement in sorted(circulation_signals.items()):
        if measurement.age is None:
            unsampled.append(reference)
            continue
        if measurement.age * 2 >= horizon:
            near_expiry.append(reference)
        else:
            updated.append(reference)
    return {'within_half_ttl': updated, 'older_readings': near_expiry, 'baseline_only': unsampled}
