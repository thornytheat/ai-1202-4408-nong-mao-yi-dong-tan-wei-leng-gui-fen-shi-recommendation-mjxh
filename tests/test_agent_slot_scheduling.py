"""早市摊位冷柜档期签发：占盘、幂等、交还消毒与时限裁决。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from stallchill.desk import ChillDesk
from stallchill.fixtures import load_scenario, load_settings, stage_initial
from stallchill.market_coolers.contracts import MarketCoolersEntry
from stallchill.slot_booking.contracts import (REJECT_SANITATION_DEADLINE, REJECT_TRAY_CAPACITY)
from stallchill.server import ROOT_ROUTE, Service


BASE = 1780000400
WEST = 'chill-west'
ZONE = '乳品冷区'


def settings(**overrides):
    merged = load_settings()
    merged.update(overrides)
    return merged


class SlotBookingHarness(unittest.TestCase):
    def setUp(self):
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / 'slots.sqlite3'
        self.clock_now = BASE
        self.desk = ChillDesk(self.path, settings(sanitation_minutes=2), lambda: self.clock_now)
        self.scenario = load_scenario()
        self.assertTrue(stage_initial(self.desk, self.scenario))

    def advance(self, seconds):
        self.clock_now += seconds
        return self.clock_now

    def query(self, **options):
        at = options.pop('at', None)
        if at is not None:
            self.clock_now = at
        form = {'request_id': options.pop('request_id', 'req-1'),
                'order_id': options.pop('order_id', 'order-1'),
                'subject': options.pop('subject', 'stall-a'),
                'text': '摊位冷柜', 'at': self.clock_now,
                'category': ZONE, 'amount': 1}
        form.update(options)
        return form

    def issue(self, **options):
        return self.desk.search(self.query(**options), 'reader')

    def return_slots(self, request_id='req-1', action_id='return-1', item=WEST, kind='return', at=None):
        if at is not None:
            self.clock_now = at
        body = {'request_id': request_id, 'action_id': action_id, 'kind': kind, 'item_id': item}
        return self.desk.feedback('reader', body)

    def hold_rows(self):
        with self.desk.ledger.transaction() as tx:
            return [dict(row) for row in tx.sql.execute('SELECT * FROM slot_holds ORDER BY hold_id')]

    def return_rows(self):
        with self.desk.ledger.transaction() as tx:
            return [dict(row) for row in tx.sql.execute('SELECT * FROM cabinet_returns ORDER BY rowid')]


class TestIssuanceAndReadback(SlotBookingHarness):
    def test_issue_writes_hold_and_receipt_shows_cabinet_start_time(self):
        receipt = self.issue(deadline=BASE + 1800)
        self.assertEqual(receipt['outcome'], 'cooler_rotation_ready')
        booking = receipt['slot_booking']
        self.assertEqual(booking['status'], 'issued')
        self.assertEqual(booking['order_id'], 'order-1')
        self.assertEqual(len(booking['decisions']), 1)
        decision = booking['decisions'][0]
        self.assertEqual(decision['cooler_code'], WEST)
        self.assertEqual(decision['adjudication'], 'immediate')
        self.assertFalse(decision['early_reserved'])
        # 无消毒在身时启柜时刻就是签发时刻。
        self.assertEqual(decision['start_at'], BASE)
        line = receipt['locker_rotation'][0]
        self.assertEqual(line['identifier'], WEST)
        self.assertEqual(line['start_at'], BASE)
        self.assertEqual(line['open_at'], BASE)
        self.assertEqual(line['cabinet_start_at'], BASE)
        self.assertEqual(line['slot']['start_at'], BASE)
        self.assertEqual(receipt['selection']['tray_choices'][0]['start_at'], BASE)
        holds = self.hold_rows()
        self.assertEqual(len(holds), 1)
        self.assertEqual(holds[0]['state'], 'confirmed')
        self.assertEqual(holds[0]['tray_sets'], 1)
        self.assertEqual(holds[0]['start_at'], BASE)
        # 回读回执即可看到启柜时刻。
        back = self.desk.receipt('reader', 'req-1')
        self.assertEqual(back['locker_rotation'][0]['start_at'], BASE)
        self.assertEqual(back['slot_booking']['decisions'][0]['start_at'], BASE)
        order = self.desk.order('reader', 'order-1')
        self.assertEqual(order['status'], 'issued')
        self.assertEqual(order['receipt']['request_id'], 'req-1')

    def test_plain_recommendation_without_order_fields_creates_no_holds(self):
        receipt = self.desk.search(self.scenario['query'], 'reader')
        self.assertNotIn('slot_booking', receipt)
        self.assertEqual(self.hold_rows(), [])

    def test_order_field_aliases_are_canonicalized(self):
        form = {'request_id': 'alias-req', 'order_no': 'ORDER-ALIAS', 'text': '摊位冷柜',
                'at': BASE, 'category': ZONE, 'amount': 1, 'receive_by': BASE + 600}
        receipt = self.desk.search(form, 'reader')
        self.assertEqual(receipt['slot_booking']['order_id'], 'ORDER-ALIAS')
        self.assertEqual(receipt['slot_booking']['receive_deadline'], BASE + 600)
        self.assertEqual(receipt['slot_booking']['decisions'][0]['receive_deadline'], BASE + 600)


class TestIdempotentOrderRetry(SlotBookingHarness):
    def test_same_request_retry_reuses_receipt_and_deducts_once(self):
        form = self.query(deadline=BASE + 1800)
        first = self.desk.search(form, 'reader')
        second = self.desk.search(form, 'reader')
        self.assertEqual(first, second)
        self.assertEqual(len(self.hold_rows()), 1)
        with self.desk.ledger.transaction() as tx:
            self.assertEqual(tx.sql.execute('SELECT COUNT(*) c FROM receipts').fetchone()['c'], 1)
            self.assertEqual(tx.sql.execute('SELECT COUNT(*) c FROM slot_orders').fetchone()['c'], 1)
            self.assertEqual(tx.sql.execute('SELECT COALESCE(SUM(tray_sets),0) s FROM slot_holds').fetchone()['s'], 1)

    def test_same_order_number_with_fresh_request_reuses_original_schedule(self):
        first = self.issue(request_id='first-req', order_id='SAME-ORDER', deadline=BASE + 1800)
        replay_form = self.query(request_id='retry-req', order_id='SAME-ORDER', deadline=BASE + 1800)
        replay = self.desk.search(replay_form, 'reader')
        self.assertEqual(replay, first)
        self.assertEqual(len(self.hold_rows()), 1)
        with self.desk.ledger.transaction() as tx:
            self.assertEqual(tx.sql.execute('SELECT COUNT(*) c FROM slot_orders').fetchone()['c'], 1)
        # 回读旧回执仍然是原档期。
        back = self.desk.receipt('reader', 'first-req')
        self.assertEqual(back['slot_booking']['order_id'], 'SAME-ORDER')

    def test_same_order_number_with_different_parameters_is_conflict(self):
        self.issue(request_id='first-req', order_id='ORDER-CONFLICT', amount=1, deadline=BASE + 1800)
        changed = self.query(request_id='second-req', order_id='ORDER-CONFLICT', amount=2, deadline=BASE + 1800)
        from stallchill.storage import Problem
        with self.assertRaises(Problem) as guard:
            self.desk.search(changed, 'reader')
        self.assertEqual(guard.exception.code, 'order_conflict')
        self.assertEqual(len(self.hold_rows()), 1)


class TestConcurrentAllocation(SlotBookingHarness):
    def test_confirmed_unreturned_trays_are_not_reallocated(self):
        # 把 chill-west 容量调成 3：每单要 2 个托盘套，最多只能确认一单。
        scenario = load_scenario()
        for change in scenario['catalog']['changes']:
            if change.get('identifier') == WEST and change.get('operation') == 'upsert':
                change['capacity'] = 3
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        desk = ChillDesk(Path(folder.name) / 'concurrent.sqlite3', settings(sanitation_minutes=2),
                         lambda: self.clock_now)
        self.assertTrue(stage_initial(desk, scenario))

        def take(index):
            form = {'request_id': f'conc-{index}', 'order_id': f'CONC-{index}', 'subject': f'stall-{index}',
                    'text': '摊位冷柜', 'at': BASE, 'category': ZONE, 'amount': 2,
                    'receive_deadline': BASE + 3600}
            return desk.search(form, 'reader')

        with ThreadPoolExecutor(max_workers=6) as pool:
            replies = list(pool.map(take, range(6)))

        issued = [r for r in replies if r['slot_booking']['status'] in ('issued', 'partial')]
        rejected = [r for r in replies if r['slot_booking']['status'] == 'rejected']
        self.assertEqual(len(issued), 1)
        self.assertEqual(len(rejected), 5)
        for receipt in rejected:
            self.assertEqual(receipt['slot_booking']['rejected'][0]['reason'], REJECT_TRAY_CAPACITY)
        with desk.ledger.transaction() as tx:
            used = tx.sql.execute(
                "SELECT COALESCE(SUM(tray_sets),0) s FROM slot_holds WHERE cooler_code=? AND state='confirmed'",
                (WEST,)).fetchone()['s']
            rows = tx.sql.execute('SELECT COUNT(*) c FROM slot_holds').fetchone()['c']
        self.assertEqual(used, 2)
        self.assertLessEqual(used, 3)
        self.assertEqual(rows, 1)

    def test_sequential_orders_respect_confirmed_hold_capacity(self):
        # 默认登记册 chill-west 容量 5；两单各 2 盘确认后，第三单 2 盘放不下。
        first = self.issue(request_id='a1', order_id='A1', amount=2, deadline=BASE + 3600)
        second = self.issue(request_id='a2', order_id='A2', amount=2, deadline=BASE + 3600)
        self.assertEqual(first['slot_booking']['status'], 'issued')
        self.assertEqual(second['slot_booking']['status'], 'issued')
        third = self.issue(request_id='a3', order_id='A3', amount=2, deadline=BASE + 3600)
        self.assertEqual(third['outcome'], 'slot_adjudication_rejected')
        self.assertEqual(third['slot_booking']['rejected'][0]['reason'], REJECT_TRAY_CAPACITY)
        with self.desk.ledger.transaction() as tx:
            used = tx.sql.execute(
                "SELECT COALESCE(SUM(tray_sets),0) s FROM slot_holds WHERE cooler_code=? AND state='confirmed'",
                (WEST,)).fetchone()['s']
        self.assertEqual(used, 4)


class TestReturnSanitationAdjudication(SlotBookingHarness):
    def _disinfecting_cabinet(self):
        """ORD-1 签发后交还：消毒 120s（自定义 settings），锚点 T+5 -> 结束 T+125。"""
        self.issue(request_id='ord-1', order_id='ORD-1', deadline=BASE + 3600)
        self.clock_now = BASE + 5
        feedback = self.return_slots(request_id='ord-1', action_id='return-1', at=BASE + 5)
        self.assertEqual(feedback['duplicate'], False)
        self.assertEqual(feedback['booking']['sanitation_end'], BASE + 125)
        return feedback

    def test_return_anchors_sanitation_and_retry_does_not_extend_wait(self):
        self._disinfecting_cabinet()
        # 同一 action_id 的交还反馈重试：记录幂等，锚点不变。
        self.clock_now = BASE + 60
        retry = self.return_slots(request_id='ord-1', action_id='return-1', at=BASE + 60)
        self.assertTrue(retry['duplicate'])
        rows = self.return_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['returned_at'], BASE + 5)
        self.assertEqual(rows[0]['sanitation_end'], BASE + 125)
        holds = self.hold_rows()
        self.assertEqual(holds[0]['state'], 'returned')
        self.assertEqual(holds[0]['returned_at'], BASE + 5)
        self.assertEqual(holds[0]['sanitation_end'], BASE + 125)
        # 旧回执的启柜时刻仍是原档期时刻，不因交还/重试改写。
        old = self.desk.receipt('reader', 'ord-1')
        self.assertEqual(old['locker_rotation'][0]['start_at'], BASE)

    def test_near_done_cabinet_can_be_early_reserved_when_deadline_allows(self):
        self._disinfecting_cabinet()
        # T+100 下单：消毒 T+125 结束；时限 T+200 仍赶得上 -> 提前占盘，启柜=T+125。
        receipt = self.issue(request_id='ord-2', order_id='ORD-2', at=BASE + 100,
                             deadline=BASE + 200)
        booking = receipt['slot_booking']
        self.assertEqual(booking['status'], 'issued')
        decision = booking['decisions'][0]
        self.assertEqual(decision['adjudication'], 'early_sanitation')
        self.assertTrue(decision['early_reserved'])
        self.assertEqual(decision['start_at'], BASE + 125)
        self.assertEqual(decision['sanitation_until'], BASE + 125)
        self.assertEqual(receipt['locker_rotation'][0]['start_at'], BASE + 125)
        # 回读回执看到启柜时刻。
        back = self.desk.receipt('reader', 'ord-2')
        self.assertEqual(back['slot_booking']['decisions'][0]['start_at'], BASE + 125)
        hold = next(h for h in self.hold_rows() if h['order_id'] == 'ORD-2')
        self.assertEqual(hold['state'], 'confirmed')
        self.assertEqual(hold['start_at'], BASE + 125)
        self.assertEqual(hold['early_reserved'], 1)

    def test_early_reservation_rejected_when_sanitation_passes_deadline(self):
        self._disinfecting_cabinet()
        # T+100 时消毒要到 T+125 才结束，而收货时限 T+120：等消毒结束必迟到。
        receipt = self.issue(request_id='ord-3', order_id='ORD-3', at=BASE + 100,
                             deadline=BASE + 120)
        self.assertEqual(receipt['outcome'], 'slot_adjudication_rejected')
        rejected = receipt['slot_booking']['rejected']
        self.assertEqual(len(rejected), 1)
        self.assertEqual(rejected[0]['reason'], REJECT_SANITATION_DEADLINE)
        self.assertEqual(rejected[0]['start_at'], BASE + 125)
        self.assertEqual([h for h in self.hold_rows() if h['order_id'] == 'ORD-3'], [])

    def test_cabinet_opens_immediately_after_sanitation_completes(self):
        self._disinfecting_cabinet()
        receipt = self.issue(request_id='ord-4', order_id='ORD-4', at=BASE + 126,
                             deadline=BASE + 9999)
        decision = receipt['slot_booking']['decisions'][0]
        self.assertEqual(decision['adjudication'], 'immediate')
        self.assertFalse(decision['early_reserved'])
        self.assertEqual(decision['start_at'], BASE + 126)

    def test_return_feedback_on_plain_receipt_still_anchors_sanitation(self):
        plain = self.desk.search(self.scenario['query'], 'reader')
        target = next(line['identifier'] for line in plain['locker_rotation']
                      if line['identifier'] == WEST)
        self.clock_now = BASE + 20
        feedback = self.desk.feedback('reader', {
            'request_id': 'first-look', 'action_id': 'plain-return', 'kind': 'return', 'item_id': target})
        self.assertEqual(feedback['booking']['sanitation_end'], BASE + 140)
        receipt = self.issue(request_id='ord-5', order_id='ORD-5', at=BASE + 80,
                             deadline=BASE + 200)
        decision = receipt['slot_booking']['decisions'][0]
        self.assertEqual(decision['adjudication'], 'early_sanitation')
        self.assertEqual(decision['start_at'], BASE + 140)

    def test_catalog_specific_sanitation_duration_overrides_setting(self):
        row = dict(self.scenario['catalog']['changes'][2])  # chill-west upsert
        row['sanitation_seconds'] = 45
        entry = MarketCoolersEntry.read(row)
        self.assertEqual(entry.sanitation_seconds, 45)
        from stallchill.slot_booking.service import SlotBookingService
        service = SlotBookingService(load_settings())
        self.assertEqual(service.sanitation_seconds(entry), 45)
        row2 = dict(self.scenario['catalog']['changes'][2])
        row2['sanitation_minutes'] = 3
        self.assertEqual(MarketCoolersEntry.read(row2).sanitation_seconds, 180)


@contextmanager
def running(desk):
    with Service(('127.0.0.1', 0), desk, 'terminal-operator', {'staff': 'staff-roster-demo'}) as service:
        thread = Thread(target=service.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        try:
            yield 'http://127.0.0.1:' + str(service.server_port)
        finally:
            service.shutdown()
            thread.join(timeout=2)


def ask(site, route, body=None, token=None, method=None):
    headers = {'Content-Type': 'application/json'}
    if token is not None:
        headers['Authorization'] = 'Bearer ' + token
    data = json.dumps(body).encode() if body is not None else None
    request = Request(site + route, data=data, headers=headers, method=method)
    try:
        with urlopen(request, timeout=5) as result:
            return result.status, json.load(result)
    except HTTPError as error:
        with error:
            return error.code, json.load(error)


class TestHttpSlotEntry(SlotBookingHarness):
    def test_http_issue_readback_return_and_retry(self):
        with running(self.desk) as site:
            body = {'request_id': 'http-1', 'order_id': 'HTTP-ORDER', 'subject': 'stall-http',
                    'text': '摊位冷柜', 'at': BASE, 'category': ZONE, 'amount': 1,
                    'receive_deadline': BASE + 1800}
            status, receipt = ask(site, ROOT_ROUTE, body)
            self.assertEqual(status, 200)
            self.assertEqual(receipt['slot_booking']['order_id'], 'HTTP-ORDER')
            self.assertEqual(receipt['locker_rotation'][0]['start_at'], BASE)

            status, back = ask(site, ROOT_ROUTE + '/receipt?request_id=http-1')
            self.assertEqual(status, 200)
            self.assertEqual(back['slot_booking']['decisions'][0]['start_at'], BASE)

            status, order = ask(site, ROOT_ROUTE + '/order?order_id=HTTP-ORDER')
            self.assertEqual(status, 200)
            self.assertEqual(order['order_id'], 'HTTP-ORDER')

            ret = {'request_id': 'http-1', 'action_id': 'http-return-1', 'kind': 'return',
                   'item_id': WEST}
            self.clock_now = BASE + 10
            status, response = ask(site, ROOT_ROUTE + '/return', ret)
            self.assertEqual(status, 200)
            self.assertFalse(response['duplicate'])
            self.assertEqual(response['booking']['sanitation_end'], BASE + 130)  # 2 min

            status, retry = ask(site, ROOT_ROUTE + '/feedback', ret)
            self.assertEqual(status, 200)
            self.assertTrue(retry['duplicate'])
            self.assertEqual(len(self.return_rows()), 1)

            # 别名签发入口同样可用。
            self.clock_now = BASE + 200
            status, alias = ask(site, ROOT_ROUTE + '/order',
                                {'request_id': 'http-2', 'order_no': 'HTTP-ORDER-2', 'text': '摊位冷柜',
                                 'at': BASE + 200, 'category': ZONE, 'amount': 1,
                                 'receive_deadline': BASE + 600})
            self.assertEqual(status, 200)
            self.assertEqual(alias['slot_booking']['order_id'], 'HTTP-ORDER-2')


class TestCompatibilityAliases(SlotBookingHarness):
    def test_explicit_issue_method_and_response_aliases(self):
        form = {'request_id': 'alias-method-req', 'order': 'BARE-ORDER', 'text': '摊位冷柜',
                'at': BASE, 'category': ZONE, 'amount': 1, 'due_at': BASE + 900,
                'open_at': BASE}
        receipt = self.desk.issue_slot(form, 'reader')
        self.assertEqual(receipt['slot_booking']['order_id'], 'BARE-ORDER')
        self.assertEqual(receipt['slot_booking']['receive_deadline'], BASE + 900)
        self.assertEqual(receipt['schedule'], receipt['slot_booking'])
        self.assertEqual(receipt['booking'], receipt['slot_booking'])
        line = receipt['locker_rotation'][0]
        self.assertEqual(line['opening_at'], BASE)
        self.assertEqual(line['schedule_start_at'], BASE)
        # 显式接单方法与主入口等价且不重复扣盘。
        again = self.desk.accept_order(form, 'reader')
        self.assertEqual(again, receipt)
        self.assertEqual(len(self.hold_rows()), 1)

    def test_service_class_aliases_share_implementation(self):
        from stallchill.slot_booking.service import SlotBookingService
        from stallchill.booking import BookingService, SlotScheduler, SlotIssuer, TrayLedger
        self.assertIs(BookingService, SlotBookingService)
        self.assertIs(SlotScheduler, SlotBookingService)
        self.assertIs(SlotIssuer, SlotBookingService)
        self.assertIs(TrayLedger, SlotBookingService)


if __name__ == '__main__':
    unittest.main()
