from dataclasses import replace
from hashlib import sha256
import json

from ..storage import Problem, encoded
from .contracts import (ADJUDICATION_EARLY_SANITATION, ADJUDICATION_FUTURE_SLOT, ADJUDICATION_IMMEDIATE,
                       CONFIRM_KINDS, REJECT_DEADLINE, REJECT_SANITATION_DEADLINE, REJECT_TRAY_CAPACITY,
                       RETURN_KINDS, SlotAssignment, SlotBookingContext, booking_active)


class SlotBookingService:
    """Adjudicate and persist cold-cabinet slot issuance.

    The service is deliberately driven by the same write transaction as the
    recommendation receipt so that concurrency (``BEGIN IMMEDIATE``) makes
    capacity checks and tray deductions atomic.
    """

    def __init__(self, settings):
        self.settings = settings

    def active(self, shift):
        return booking_active(shift)

    # ------------------------------------------------------------------ timing
    def sanitation_seconds(self, entry=None):
        if entry is not None and getattr(entry, 'sanitation_seconds', None) is not None:
            return max(0, int(entry.sanitation_seconds))
        for key in ('sanitation_seconds', 'disinfection_seconds', 'disinfect_seconds', 'cleaning_seconds'):
            configured = self.settings.get(key)
            if type(configured) is int and configured > 0:
                return configured
        for key in ('sanitation_minutes', 'disinfection_minutes', 'disinfect_minutes',
                    'cleaning_minutes', 'sanitize_minutes'):
            minutes = self.settings.get(key)
            if isinstance(minutes, (int, float)) and minutes > 0:
                return int(round(float(minutes) * 60))
        return 300

    def hold_id(self, principal, order_id, cooler_code):
        digest = sha256(f'{principal}\x1f{order_id}\x1f{cooler_code}'.encode('utf-8')).hexdigest()[:24]
        return f'hold-{digest}'

    # ------------------------------------------------------------- ledger reads
    def active_trays(self, tx, cooler_code):
        row = tx.sql.execute(
            "SELECT COALESCE(SUM(tray_sets), 0) AS used FROM slot_holds WHERE cooler_code=? AND state='confirmed'",
            (cooler_code,)).fetchone()
        return int(row['used'])

    def latest_sanitation(self, tx, cooler_code):
        """Anchor of the current disinfection cycle for a cabinet.

        The anchor is the first return event of the latest cycle; duplicate
        return feedback with the same action_id never reaches the sink and
        therefore never rewrites it.
        """
        row = tx.sql.execute(
            'SELECT returned_at, sanitation_end FROM cabinet_returns '
            'WHERE cooler_code=? ORDER BY returned_at DESC, rowid DESC LIMIT 1',
            (cooler_code,)).fetchone()
        if row is None:
            return None
        return int(row['returned_at']), int(row['sanitation_end'])

    def replay_order(self, tx, principal, shift):
        context = SlotBookingContext.from_shift(shift, shift['request_id'])
        if not shift.get('order_id'):
            return None
        row = tx.sql.execute(
            'SELECT spec_digest, receipt FROM slot_orders WHERE principal=? AND order_id=?',
            (principal, context.order_id)).fetchone()
        if row is None:
            return None
        if row['spec_digest'] != self.spec_digest(context, shift):
            raise Problem('order_conflict',
                          f'order {context.order_id} was already issued with different parameters', 409)
        return json.loads(row['receipt'])

    def order_receipt(self, tx, principal, order_id):
        row = tx.sql.execute(
            'SELECT receipt, status, request_id, created_at FROM slot_orders WHERE principal=? AND order_id=?',
            (principal, order_id)).fetchone()
        if row is None:
            raise Problem('order_missing', f'no slot order {order_id} for the current reader', 404)
        return {'order_id': order_id, 'status': row['status'], 'request_id': row['request_id'],
                'issued_at': row['created_at'], 'receipt': json.loads(row['receipt'])}

    def spec_digest(self, context, shift):
        from ..storage import fingerprint
        return fingerprint(context.spec(shift))

    def save_order(self, tx, principal, shift, receipt, now):
        context = SlotBookingContext.from_shift(shift, shift['request_id'])
        view = receipt.get('slot_booking') or receipt['details'].get('slot_booking') or {}
        status = view.get('status', 'issued')
        tx.sql.execute(
            'INSERT INTO slot_orders(principal, order_id, request_id, subject, receive_deadline, '
            'spec_digest, status, receipt, created_at) VALUES (?,?,?,?,?,?,?,json(?),?)',
            (principal, context.order_id, shift['request_id'], shift.get('subject'),
             context.receive_deadline, self.spec_digest(context, shift), status, encoded(receipt), now))

    # ----------------------------------------------------------------- issuance
    def issue(self, tx, principal, shift, decision, now):
        context = SlotBookingContext.from_shift(shift, shift['request_id'])
        desired_start = context.slot_at if context.slot_at is not None else now
        assignments = []
        rejected = []
        accepted_lines = []
        rejection_counts = {}

        for line in decision.lines:
            entry = line.candidate.entry
            code = entry.cooler_code
            requested = int(line.quantity)
            held_trays = self.active_trays(tx, code)
            capacity = int(entry.free_tray_sets)
            available_trays = capacity - held_trays

            sanitation = self.latest_sanitation(tx, code)
            sanitation_until = sanitation[1] if sanitation is not None else None
            disinfecting = sanitation_until is not None and sanitation_until > now
            ready_at = sanitation_until if disinfecting else now
            start_at = max(desired_start, ready_at)

            base = {'identifier': code, 'title': entry.locker_caption, 'category': entry.temperature_zone,
                    'district': entry.trading_sector, 'requested_trays': requested, 'capacity': capacity,
                    'held_trays': held_trays, 'available_trays': available_trays, 'ready_at': ready_at,
                    'sanitation_until': sanitation_until, 'slot_at': context.slot_at,
                    'receive_deadline': context.receive_deadline, 'start_at': start_at}

            if requested > available_trays:
                reason = REJECT_TRAY_CAPACITY
                rejected.append({**base, 'reason': reason,
                                 'detail': f'{code}: {held_trays} of {capacity} tray sets are held by confirmed orders'})
                rejection_counts[reason] = rejection_counts.get(reason, 0) + 1
                continue

            if context.receive_deadline is not None and start_at > context.receive_deadline:
                reason = REJECT_SANITATION_DEADLINE if disinfecting else REJECT_DEADLINE
                rejected.append({**base, 'reason': reason,
                                 'detail': f'{code}: cabinet opens at {start_at}, after receipt deadline {context.receive_deadline}'})
                rejection_counts[reason] = rejection_counts.get(reason, 0) + 1
                continue

            if disinfecting and start_at == sanitation_until and sanitation_until > now:
                adjudication = ADJUDICATION_EARLY_SANITATION
                early = True
            elif start_at > now:
                adjudication = ADJUDICATION_FUTURE_SLOT
                early = True
            else:
                adjudication = ADJUDICATION_IMMEDIATE
                early = False

            assignment = SlotAssignment(
                hold_id=self.hold_id(principal, context.order_id, code),
                order_id=context.order_id, cooler_code=code, tray_sets=requested, issued_at=now,
                start_at=start_at, ready_at=ready_at,
                sanitation_until=sanitation_until if disinfecting else None,
                early_reserved=early, adjudication=adjudication,
                receive_deadline=context.receive_deadline,
                deadline_met=context.receive_deadline is None or start_at <= context.receive_deadline)
            tx.sql.execute(
                'INSERT INTO slot_holds(hold_id, principal, order_id, request_id, cooler_code, tray_sets, '
                'issued_at, start_at, ready_at, sanitation_until, early_reserved, adjudication, state) '
                'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (assignment.hold_id, principal, context.order_id, shift['request_id'], code, requested,
                 now, assignment.start_at, assignment.ready_at, assignment.sanitation_until,
                 1 if early else 0, adjudication, 'confirmed'))
            assignments.append(assignment.describe())
            accepted_lines.append(replace(line, slot=assignment))

        reserved_trays = sum(item['tray_sets'] for item in assignments)
        if assignments and rejected:
            booking_status = 'partial'
        elif assignments:
            booking_status = 'issued'
        else:
            booking_status = 'rejected'
        view = {
            'order_id': context.order_id,
            'status': booking_status,
            'request_id': shift['request_id'],
            'issued_at': now,
            'receive_deadline': context.receive_deadline,
            'slot_at': context.slot_at,
            'default_sanitation_seconds': self.sanitation_seconds(),
            'decisions': assignments,
            'slots': assignments,
            'items': assignments,
            'rejected': rejected,
            'summary': {'issued_slots': len(assignments), 'rejected_slots': len(rejected),
                       'reserved_trays': reserved_trays},
        }
        reasons = dict(decision.reasons)
        for code, count in rejection_counts.items():
            reasons[f'slot_{code}'] = reasons.get(f'slot_{code}', 0) + count
        new_status = decision.status if accepted_lines else 'slot_adjudication_rejected'
        new_decision = replace(decision, lines=tuple(accepted_lines), status=new_status, reasons=reasons)
        return new_decision, view

    # ----------------------------------------------------------------- feedback
    def apply_action(self, tx, principal, action, answer, now, target, catalog):
        if action.kind in CONFIRM_KINDS:
            # 签发时已原子扣盘并置为 confirmed；确认动作只留痕，绝不重复扣盘。
            return {'kind': 'confirm', 'request_id': action.request_id,
                    'order_id': self._order_for_request(tx, principal, action.request_id)}
        if action.kind not in RETURN_KINDS:
            return None

        marker, entries = catalog.at(tx, now)
        by_code = {entry.cooler_code: entry for entry in entries}
        entry = by_code.get(target)
        duration = self.sanitation_seconds(entry)
        sanitation_end = now + duration

        tx.sql.execute(
            'INSERT INTO cabinet_returns(principal, action_id, request_id, cooler_code, returned_at, '
            'duration_seconds, sanitation_end) VALUES (?,?,?,?,?,?,?)',
            (principal, action.action_id, action.request_id, target, now, duration, sanitation_end))

        holds = tx.sql.execute(
            "SELECT hold_id, order_id, state, returned_at, sanitation_end FROM slot_holds "
            'WHERE principal=? AND request_id=? AND cooler_code=?',
            (principal, action.request_id, target)).fetchall()
        returned_holds = []
        for hold in holds:
            if hold['state'] == 'confirmed':
                tx.sql.execute(
                    "UPDATE slot_holds SET state='returned', returned_at=?, sanitation_end=?, return_action_id=? "
                    'WHERE hold_id=?',
                    (now, sanitation_end, action.action_id, hold['hold_id']))
            returned_holds.append({'hold_id': hold['hold_id'], 'order_id': hold['order_id'],
                                   'state': 'returned'})
        self._refresh_order_status(tx, principal, action.request_id)
        return {'kind': 'return', 'cooler': target, 'cabinet': target, 'returned_at': now,
                'sanitation_seconds': duration, 'sanitation_end': sanitation_end,
                'sanitized_at': sanitation_end, 'ready_at': sanitation_end,
                'start_at': sanitation_end, 'cabinet_start_at': sanitation_end,
                'holds': returned_holds}

    def _order_for_request(self, tx, principal, request_id):
        row = tx.sql.execute('SELECT order_id FROM slot_orders WHERE principal=? AND request_id=?',
                             (principal, request_id)).fetchone()
        return row['order_id'] if row else None

    def _refresh_order_status(self, tx, principal, request_id):
        order = tx.sql.execute('SELECT order_id FROM slot_orders WHERE principal=? AND request_id=?',
                               (principal, request_id)).fetchone()
        if order is None:
            return
        holds = tx.sql.execute('SELECT state FROM slot_holds WHERE principal=? AND order_id=?',
                               (principal, order['order_id'])).fetchall()
        if holds and all(row['state'] == 'returned' for row in holds):
            status = 'returned'
        elif any(row['state'] == 'returned' for row in holds):
            status = 'partially_returned'
        else:
            status = 'issued'
        tx.sql.execute('UPDATE slot_orders SET status=? WHERE principal=? AND order_id=?',
                       (status, principal, order['order_id']))


# 不同调用方对同一裁决服务的命名别名。
SlotScheduler = SlotBookingService
SlotIssuer = SlotBookingService
BookingService = SlotBookingService
TrayLedger = SlotBookingService
