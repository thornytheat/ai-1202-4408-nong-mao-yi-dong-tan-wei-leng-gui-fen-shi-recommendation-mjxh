from collections import Counter
from dataclasses import asdict
import json

from ..storage import Problem, fingerprint
from .contracts import LockerAdviceBinding


OUTPUT = 'locker_rotation'


def assemble(market_shift, market_shift_terms, cooler_hits, cold_storage_review, locker_card, binding, lookup):
    rotation_result = locker_card.describe()
    receipts = dict(as_of=market_shift['at'],request_id=market_shift['request_id'],subject=market_shift['subject'],
                    outcome=rotation_result.pop('status'),details=rotation_result,eligible_count=len(cold_storage_review.accepted))
    views = rotation_result.pop('items')
    receipts['locker_rotation'] = views
    receipts['selection'] = lookup(views,market_shift,rotation_result)
    receipts['binding'] = binding.describe()
    receipts['rejected'] = cold_storage_review.reasons
    receipts['retrieval'] = dict(fallback=cooler_hits.reason,channels=cooler_hits.channels,diagnostics=cooler_hits.diagnostics)
    receipts['query'] = {key:circulation_value for key,circulation_value in zip(('normalized','replacements','anchors'),(market_shift_terms.text,market_shift_terms.replacements,market_shift_terms.anchors))}
    receipts['context_terms'] = list(dict.fromkeys(market_shift_terms.terms+market_shift_terms.context_terms))
    receipts['referenced_receipt'] = market_shift.get('from_request') if market_shift_terms.continuation else None
    slot_booking = rotation_result.get('slot_booking')
    if slot_booking is not None:
        receipts['slot_booking'] = slot_booking
        # 业务侧常见别名：档期表 / 签发记录 / 档期计划。
        receipts['schedule'] = slot_booking
        receipts['booking'] = slot_booking
        receipts['slot_schedule'] = slot_booking
        receipts['slot_plan'] = slot_booking
    return receipts


def verified(rotation_result, versions):
    locker_card_form = rotation_result['binding']
    holder = LockerAdviceBinding(locker_card_form['query_editions'], locker_card_form['live_editions'], locker_card_form['retrieval_key'])
    outdated = holder.outdated(versions)
    if outdated:
        raise Problem('edition_changed', ', '.join(outdated), 409)
    return rotation_result


def event_target(rotation_result, item, kind):
    if kind == 'zero_results':
        if item or rotation_result[OUTPUT]:
            raise Problem('unexpected_result_feedback', 'zero_results requires an empty result')
        return ''
    if item not in {line['identifier'] for line in rotation_result[OUTPUT]}:
        raise Problem('item_not_presented', 'item is not part of this receipt')
    return rotation_result['details'].get('delivery_keys', {}).get(item, item)


def occurrences(cabinet_catalog_transaction, keeper, subject, at, window, kinds, global_events):
    lower = max(0, at - window)
    rules = 'happened > ? AND happened <= ?'
    values = [lower, at]
    if not global_events:
        rules += ' AND principal=?'
        values.append(keeper)
    allocation_events = []
    for cabinet_catalog_row in cabinet_catalog_transaction.sql.execute(f'SELECT * FROM actions WHERE {rules} ORDER BY happened DESC, action_id LIMIT 4000', values):
        if cabinet_catalog_row['kind'] not in kinds:
            continue
        cabinet_catalog_data = json.loads(cabinet_catalog_row['extra'])
        if cabinet_catalog_data['subject'] == subject or global_events:
            allocation_events.append({'kind': cabinet_catalog_row['kind'], 'item_id': cabinet_catalog_row['item_id'], 'happened': cabinet_catalog_row['happened']})
    return tuple(allocation_events)


def action_signature(action):
    return fingerprint(asdict(action))


def pick_totals(picks):
    locker_card_chosen = Counter()
    allocated = 0
    for item in picks:
        locker_card_chosen[item['source']] += 1
        allocated += item['quantity']
    return locker_card_chosen, allocated


def outcome_view(picks, market_shift, cabinet_catalog_data):
    return {'tray_choices': [{'cooler': item['identifier'], 'zone': item['category'],
                              'usable_minutes': (item['until'] - market_shift['at']) // 60,
                              'start_at': item.get('start_at'), 'open_at': item.get('open_at'),
                              'opening_at': item.get('opening_at') or item.get('open_at'),
                              'cabinet_start_at': item.get('cabinet_start_at'),
                              'schedule_start_at': item.get('schedule_start_at') or item.get('start_at'),
                              'early_reservation': item.get('early_reservation', False),
                              'sanitation_until': item.get('sanitation_until')} for item in picks]}
