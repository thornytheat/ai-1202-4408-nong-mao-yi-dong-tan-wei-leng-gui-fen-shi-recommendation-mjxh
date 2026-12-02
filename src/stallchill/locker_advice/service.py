import json

from ..storage import Problem, encoded, fingerprint
from .audit import action_signature, assemble, event_target, occurrences, outcome_view, verified
from .contracts import LockerAdviceAction


class LockerAdviceReceipts:
    def __init__(self, settings):
        self.settings = settings

    def request_key(self, market_shift):
        # An omitted time stays absent from the retry signature.
        return fingerprint(market_shift)

    def cached(self, cabinet_catalog_transaction, keeper, request_id, digest, editions):
        cabinet_catalog_previous = cabinet_catalog_transaction.receipt(keeper, request_id)
        if cabinet_catalog_previous is None:
            return None
        token, rotation_result = cabinet_catalog_previous
        if digest != token:
            raise Problem('request_conflict', 'same request_id with different parameters', 409)
        return verified(rotation_result, editions)

    def retrieve(self, cabinet_catalog_transaction, keeper, request_id, editions):
        stored = cabinet_catalog_transaction.receipt(keeper, request_id)
        if stored is None:
            raise Problem('receipt_missing', 'no receipt for the current reader', 404)
        return verified(stored[1], editions)

    def write(self, cabinet_catalog_transaction, keeper, market_shift, digest, market_shift_terms, cooler_hits, cold_storage_review, locker_card, binding):
        rotation_result = assemble(market_shift, market_shift_terms, cooler_hits, cold_storage_review, locker_card, binding, outcome_view)
        cabinet_catalog_transaction.save_receipt(keeper, market_shift['request_id'], digest, rotation_result)
        return json.loads(encoded(rotation_result))

    def recheck(self, cabinet_catalog_transaction, rotation_result, keeper, now, cabinet_catalog, cold_storage_constraints):
        saved = {line['identifier'] for line in rotation_result['locker_rotation']}
        if not saved:
            return rotation_result
        generation = rotation_result['binding']['query_editions']['catalog']['generation']
        published, current_entries = cabinet_catalog.at(cabinet_catalog_transaction, now)
        if generation != published['generation'] and not self.settings['citations']:
            current_entries = cabinet_catalog.at(cabinet_catalog_transaction, rotation_result['as_of'])[1]
        targets = tuple(cooler for cooler in current_entries if cooler.cooler_code in saved)
        tray_space_permitted = cold_storage_constraints.covers(cabinet_catalog_transaction, keeper, targets, now)
        if saved != tray_space_permitted:
            raise Problem('eligibility_changed', 'cited or selected entries are no longer available', 409)
        return rotation_result

    def history(self, cabinet_catalog_transaction, keeper, subject, at):
        return occurrences(cabinet_catalog_transaction, keeper, subject, at, self.settings['event_horizon'], self.settings['actions'],
                           self.settings['shared_history'])

    def feedback(self, cabinet_catalog_transaction, keeper, raw, time, editions, recheck, event_sink=None):
        action = LockerAdviceAction.read(raw)
        if self.settings['shared_history'] and keeper not in self.settings['feedback_authorities']:
            raise Problem('feedback_authority_required', 'shared attendance requires staff', 403)
        if action.kind not in self.settings['actions']:
            raise Problem('unknown_feedback', action.kind)
        signature = action_signature(action)
        cabinet_catalog_previous = cabinet_catalog_transaction.action(keeper, action.action_id)
        if cabinet_catalog_previous is not None:
            if json.loads(cabinet_catalog_previous['extra'])['signature'] != signature:
                raise Problem('action_conflict', action.action_id, 409)
            return {'action_id': action.action_id, 'recorded_at': cabinet_catalog_previous['happened'], 'duplicate': True}
        answer = recheck(self.retrieve(cabinet_catalog_transaction, keeper, action.request_id, editions))
        if time < answer['as_of']:
            raise Problem('early_feedback', 'feedback cannot precede the decision')
        tray_space_target = event_target(answer, action.item_id, action.kind)
        routing = answer['details'].get('routing', {})
        cabinet_catalog_transaction.save_action(keeper, action.action_id, action.request_id, tray_space_target, action.kind, time,
                       {'signature': signature, 'subject': answer['subject'], 'note': action.note,
                        'variant': routing.get('variant'), 'experiment': routing.get('name')})
        booking_result = None
        if event_sink is not None:
            booking_result = event_sink(cabinet_catalog_transaction, action, answer, time, tray_space_target)
        response = {'action_id': action.action_id, 'recorded_at': time, 'duplicate': False}
        if booking_result is not None:
            response['booking'] = booking_result
        return response
