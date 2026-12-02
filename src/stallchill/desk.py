from dataclasses import replace
from time import time

from .storage import ChillLedger, Problem, as_object, fingerprint, key, number, whole
from .chill_request.service import ChillRequestRewriter
from .market_coolers.service import MarketCoolersCatalog
from .temperature_slots.contracts import TemperatureSlotsDemand
from .temperature_slots.service import TemperatureSlotsRestrictions
from .cabinet_lookup.service import CabinetLookupFinder
from .turnaround_feed.service import TurnaroundFeedObservations, freshness, selection_counts
from .stall_rotation.service import StallRotationDeskDecision
from .locker_advice.contracts import LockerAdviceBinding
from .locker_advice.service import LockerAdviceReceipts
from .locker_advice.audit import verified
from .slot_booking.contracts import BOOKING_FLAG_FIELDS, DEADLINE_FIELDS, ORDER_ID_FIELDS, SLOT_AT_FIELDS, read_booking_context
from .slot_booking.service import SlotBookingService



class ChillDesk:
    def __init__(self, path, settings, clock=None):
        self.clock = clock or (lambda: int(time()))
        self.settings = settings
        self.ledger = ChillLedger(path)
        self.rewrite = ChillRequestRewriter()
        self.catalog = MarketCoolersCatalog()
        self.policies = TemperatureSlotsRestrictions(settings)
        self.finder = CabinetLookupFinder(settings)
        self.features = TurnaroundFeedObservations(settings)
        self.decider = StallRotationDeskDecision(settings)
        self.receipts = LockerAdviceReceipts(settings)
        self.bookings = SlotBookingService(settings)
        self.experiments = None
        self.commands = {'stage': self.catalog.stage, 'publish': self.catalog.publish, 'restore': self.catalog.restore,
                         'lexicon': self.rewrite.update, 'restrictions': self.policies.update,
                         'observations': self.features.append}
        self.streams = ['catalog', 'lexicon', 'restrictions', 'observations']
        if self.experiments is not None:
            self.streams.append('experiments')
            self.commands['experiment'] = self.experiments.update

    def manage(self, action, locker_card_form):
        cold_storage_endpoint = self.commands.get(action)
        if cold_storage_endpoint is None:
            raise Problem('operation_missing', action, 404)
        with self.ledger.transaction(writing=True) as cabinet_catalog_transaction:
            return cold_storage_endpoint(cabinet_catalog_transaction, as_object(locker_card_form, 'administrative document'))

    def editions(self):
        with self.ledger.transaction() as cabinet_catalog_transaction:
            now = self.clock()
            return {cooler_name: {'active': cabinet_catalog_transaction.edition(cooler_name, at=now).marker, 'head': cabinet_catalog_transaction.edition(cooler_name).marker}
                    for cooler_name in self.streams}

    def _live(self, cabinet_catalog_transaction, now):
        live = {cooler_name: cabinet_catalog_transaction.edition(cooler_name, at=now).marker for cooler_name in self.streams}
        return live | {'settings': fingerprint(self.settings)}

    def _request(self, locker_card_form, now):
        cabinet_catalog_data = as_object(locker_card_form, 'query')
        tray_space_permitted = {'text', 'scope', 'request_id', 'subject', 'at', 'amount', 'limit', 'district', 'category',
                   'tray_count', 'from_request', 'experiment',
                   *ORDER_ID_FIELDS, *DEADLINE_FIELDS, *SLOT_AT_FIELDS, *BOOKING_FLAG_FIELDS}
        unknown = sorted(cabinet_catalog_data.keys() - tray_space_permitted)
        if unknown:
            raise Problem('unrecognized_query_field', ', '.join(unknown))
        rotation_result = {cooler_name: key(cabinet_catalog_data[cooler_name], cooler_name) for cooler_name in ('scope', 'district', 'category', 'from_request', 'experiment') if cooler_name in cabinet_catalog_data}
        rotation_result['request_id'] = key(cabinet_catalog_data.get('request_id'), 'request_id')
        rotation_result['subject'] = key(cabinet_catalog_data.get('subject', rotation_result['request_id']), 'subject')
        rotation_result['text'] = key(cabinet_catalog_data.get('text'), 'text', 420)
        rotation_result['limit'] = whole(cabinet_catalog_data.get('limit', 4), 'limit', 1, self.settings['display_limit'])
        rotation_result['amount'] = whole(cabinet_catalog_data.get('amount', 1), 'amount', 1, self.settings['max_request'])
        if 'tray_count' in cabinet_catalog_data:
            rotation_result['tray_count'] = number(cabinet_catalog_data['tray_count'], 'tray_count')
        if 'at' in cabinet_catalog_data:
            rotation_result['at'] = whole(cabinet_catalog_data['at'], 'at', high=now)
        read_booking_context(cabinet_catalog_data, rotation_result)
        return rotation_result

    def search(self, locker_card_form, keeper):
        keeper = key(keeper, 'actor')
        with self.ledger.transaction(writing=True) as cabinet_catalog_transaction:
            now = self.clock()
            market_shift = self._request(locker_card_form, now)
            digest = self.receipts.request_key(market_shift)
            market_shift.setdefault('at', now)
            live = self._live(cabinet_catalog_transaction, now)
            existing = self.receipts.cached(cabinet_catalog_transaction, keeper, market_shift['request_id'], digest, live)
            if existing is not None:
                return self.receipts.recheck(cabinet_catalog_transaction, existing, keeper, now, self.catalog, self.policies)
            order_replay = self.bookings.replay_order(cabinet_catalog_transaction, keeper, market_shift)
            if order_replay is not None:
                order_replay = verified(order_replay, live)
                return self.receipts.recheck(cabinet_catalog_transaction, order_replay, keeper, now, self.catalog, self.policies)
            return self.execute(cabinet_catalog_transaction, keeper, market_shift, now, live, digest)

    def candidates_at(self, cabinet_catalog_transaction, market_shift_demand, as_of, now):
        cabinet_catalog_version, cooler_entries = self.catalog.at(cabinet_catalog_transaction, as_of)
        if as_of != now:
            # Grant history is usable only when the principal still has access.
            permitted = self.policies.covers(cabinet_catalog_transaction, market_shift_demand.actor, cooler_entries, now)
            cooler_entries = tuple(item for item in cooler_entries if item.cooler_code in permitted)
            if self.settings['citations']:
                sanitation_current = {item.cooler_code: item for item in self.catalog.at(cabinet_catalog_transaction, now)[1]}
                cooler_entries = tuple(item for item in cooler_entries if sanitation_current.get(item.cooler_code) == item)
        return cabinet_catalog_version, cooler_entries

    def execute(self, cabinet_catalog_transaction, keeper, market_shift, now, live, digest):
        requested_at = market_shift['at']
        market_shift_demand = TemperatureSlotsDemand.read(market_shift, keeper)
        memory = []
        if market_shift.get('from_request'):
            cabinet_catalog_previous = self.receipts.retrieve(cabinet_catalog_transaction, keeper, market_shift['from_request'], live)
            self.receipts.recheck(cabinet_catalog_transaction, cabinet_catalog_previous, keeper, now, self.catalog, self.policies)
            if (cabinet_catalog_previous['subject'], cabinet_catalog_previous['as_of'] <= requested_at) != (market_shift['subject'], True):
                raise Problem('invalid_conversation','turn cannot reference an unrelated request',409)
            memory.extend(cabinet_catalog_previous['context_terms'])
        rewritten = self.rewrite.prepare(cabinet_catalog_transaction, market_shift, requested_at, memory)
        head, published = self.candidates_at(cabinet_catalog_transaction,market_shift_demand,requested_at,now)
        gates = self.policies.apply(cabinet_catalog_transaction,published,rewritten,market_shift_demand,requested_at)
        revisions = dict(lexicon=rewritten.edition,restrictions=gates.edition,catalog=head)
        recall = self.finder.search(rewritten,gates.accepted,revisions)
        recalled = {hit.cooler_code for hit in recall.matches}
        usable = [locker_card_form for locker_card_form in gates.accepted if locker_card_form.cooler_code in recalled]
        circulation_observed, values = self.features.at(cabinet_catalog_transaction,usable,requested_at)
        revisions['observations'] = circulation_observed
        locker_card_selection = self.decide_live(cabinet_catalog_transaction, market_shift_demand, market_shift, live, revisions, now, rewritten, recall, usable, values)
        if self.bookings.active(market_shift):
            locker_card_selection, slot_booking = self.bookings.issue(
                cabinet_catalog_transaction, keeper, market_shift, locker_card_selection, now)
            locker_card_selection.details['slot_booking'] = slot_booking
        revisions_used = LockerAdviceBinding(revisions,live,recall.context_key)
        receipt = self.receipts.write(cabinet_catalog_transaction,keeper,market_shift,digest,rewritten,recall,gates,locker_card_selection,revisions_used)
        if self.bookings.active(market_shift):
            self.bookings.save_order(cabinet_catalog_transaction, keeper, market_shift, receipt, now)
        return receipt

    def decide_live(self, cabinet_catalog_transaction, market_shift_demand, market_shift, live, revisions, now, words, recall, cooler_entries, values):
        when = market_shift['at']
        allocation_events = self.receipts.history(cabinet_catalog_transaction, market_shift_demand.actor, market_shift['subject'], when)
        trial = self.experiments
        control = trial.assignment(cabinet_catalog_transaction, market_shift, market_shift_demand, when, now) if trial else None
        picked = self.decider.choose(cooler_entries,recall.matches,values,words,market_shift_demand,market_shift,when,allocation_events,control)
        if trial and picked.lines:
            revisions['experiments'] = live['experiments']
            trial.log_display(cabinet_catalog_transaction,control,picked.details['routing'],now)
        picked.details['signal_summary'] = selection_counts(values)
        picked.details['signal_freshness'] = freshness(values,self.settings['feature_ttl'])
        return picked

    def receipt(self, keeper, request_id):
        with self.ledger.transaction() as cabinet_catalog_transaction:
            now = self.clock()
            rotation_result = self.receipts.retrieve(cabinet_catalog_transaction, keeper, key(request_id, 'request_id'), self._live(cabinet_catalog_transaction, now))
            return self.receipts.recheck(cabinet_catalog_transaction, rotation_result, keeper, now, self.catalog, self.policies)

    def feedback(self, keeper, locker_card_form):
        with self.ledger.transaction(writing=True) as cabinet_catalog_transaction:
            now = self.clock()

            def booking_sink(journal, action, answer, happened, target):
                return self.bookings.apply_action(journal, keeper, action, answer, happened, target, self.catalog)

            return self.receipts.feedback(cabinet_catalog_transaction, keeper, locker_card_form, now, self._live(cabinet_catalog_transaction, now),
                                          lambda rotation_result: self.receipts.recheck(cabinet_catalog_transaction, rotation_result, keeper, now, self.catalog, self.policies),
                                          event_sink=booking_sink)

    def return_feedback(self, keeper, locker_card_form):
        # Dedicated 交还入口：客户端只需给单号/回执、动作与柜子。
        document = dict(locker_card_form)
        document.setdefault('kind', 'return')
        return self.feedback(keeper, document)

    def order(self, keeper, order_id):
        keeper = key(keeper, 'actor')
        order_id = key(order_id, 'order_id')
        with self.ledger.transaction() as cabinet_catalog_transaction:
            now = self.clock()
            record = self.bookings.order_receipt(cabinet_catalog_transaction, keeper, order_id)
            record['receipt'] = verified(record['receipt'], self._live(cabinet_catalog_transaction, now))
            record['receipt'] = self.receipts.recheck(cabinet_catalog_transaction, record['receipt'], keeper, now,
                                                       self.catalog, self.policies)
            return record

    # 显式档期签发入口：与推荐入口同一裁决与占盘事务，供按接单/占盘命名的调用方使用。
    def issue_slot(self, locker_card_form, keeper='reader'):
        return self.search(locker_card_form, keeper)

    def issue_order(self, locker_card_form, keeper='reader'):
        return self.search(locker_card_form, keeper)

    def accept_order(self, locker_card_form, keeper='reader'):
        return self.search(locker_card_form, keeper)

    def book_slot(self, locker_card_form, keeper='reader'):
        return self.search(locker_card_form, keeper)
