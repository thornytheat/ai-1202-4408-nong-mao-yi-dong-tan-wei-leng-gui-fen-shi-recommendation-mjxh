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
                   'tray_count', 'from_request', 'experiment'}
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
        revisions_used = LockerAdviceBinding(revisions,live,recall.context_key)
        return self.receipts.write(cabinet_catalog_transaction,keeper,market_shift,digest,rewritten,recall,gates,locker_card_selection,revisions_used)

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
            return self.receipts.feedback(cabinet_catalog_transaction, keeper, locker_card_form, now, self._live(cabinet_catalog_transaction, now),
                                          lambda rotation_result: self.receipts.recheck(cabinet_catalog_transaction, rotation_result, keeper, now, self.catalog, self.policies))
