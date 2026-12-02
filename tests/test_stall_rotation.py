from dataclasses import replace
import unittest

from stallchill.fixtures import load_scenario, load_settings
from stallchill.market_coolers.contracts import MarketCoolersEntry
from stallchill.temperature_slots.contracts import TemperatureSlotsDemand
from stallchill.chill_request.contracts import ChillRequestInquiry
from stallchill.chill_request.service import token_values
from stallchill.turnaround_feed.contracts import TurnaroundFeedFeature
from stallchill.cabinet_lookup.contracts import CabinetLookupMatch
from stallchill.stall_rotation.contracts import StallRotationCandidate, StallRotationDecisionInput
from stallchill.stall_rotation.selection import plan


class TestDecision(unittest.TestCase):
    def setUp(self):
        self.settings = load_settings()
        scenario = load_scenario()
        rows = scenario['catalog']['changes'][:3]
        self.candidates = tuple(StallRotationCandidate(MarketCoolersEntry.read(row), CabinetLookupMatch(row['identifier'],(),0.17,0.85),
                                          TurnaroundFeedFeature(value,'live',0,None))
                                for row, value in zip(rows, (8, 12, 13)))
        first = scenario['query']
        terms = token_values('共享冷藏')
        self.view = StallRotationDecisionInput(ChillRequestInquiry('共享冷藏', terms, (), (), (), (), {}), TemperatureSlotsDemand.read(first,'reader'),
                                  first['at'],first['limit'],first['subject'],first['request_id'],(),{})

    def decide(self, candidates=None, view=None):
        return plan(self.candidates if candidates is None else candidates, view or self.view, self.settings)

    def test_empty_candidates_have_typed_reason(self):
        self.assertEqual(self.decide(()).reasons, {'no_candidates':1})

    def test_online_business_outcome_from_measured_inputs(self):
        result = self.decide()
        self.assertEqual(result.status, 'cooler_rotation_ready')
        self.assertTrue(result.lines)
        supplied = {item.cooler_code:item.entry.free_tray_sets for item in self.candidates}
        self.assertTrue(all(0 < item.quantity <= supplied[item.candidate.cooler_code] for item in result.lines))

    def test_optional_order_is_deterministic(self):
        result = self.decide()
        backwards = self.decide(tuple(reversed(self.candidates)))
        self.assertEqual(backwards, result)

    def test_display_budget_caps_recommendations(self):
        result = self.decide(view=replace(self.view,limit=1))
        self.assertLessEqual(len(result.lines),1)

    def test_domain_edge_changes_actual_recommendation(self):
        changed = tuple(replace(item,entry=replace(item.entry,temperature_zone='同一冷区')) for item in self.candidates)
        plan = self.decide(changed)
        self.assertEqual(len(plan.lines),1)
        self.assertEqual(plan.details['temperature_zones'],{'同一冷区':1})

    def test_explanation_tracks_the_returned_items(self):
        result = self.decide()
        documents = result.describe()['items']
        observed = {item.cooler_code:item.feature.value for item in self.candidates}
        for item in documents:
            self.assertEqual(item['signals']['value'], observed[item['identifier']])
            self.assertTrue(item['reason'])
