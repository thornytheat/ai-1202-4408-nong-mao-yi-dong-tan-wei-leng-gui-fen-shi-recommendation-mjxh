from dataclasses import asdict, dataclass

from ..storage import Problem, key, whole

# 单号在请求中的常见叫法；归一化为 order_id。
ORDER_ID_FIELDS = ('order_id', 'order_no', 'order_number', 'order_code', 'order_ref', 'order',
                   'ticket_id', 'ticket_no', 'ticket_number', 'bill_no', 'bill_id', 'manifest_id',
                   'arrival_id', 'receipt_no')
# 收货时限（UTC Unix 秒）的常见叫法；归一化为 receive_deadline。
DEADLINE_FIELDS = ('receive_deadline', 'receipt_deadline', 'receive_deadline_at', 'deadline_at',
                   'deadline', 'due_at', 'due', 'receive_by', 'received_by',
                   'delivery_deadline', 'delivery_by', 'delivery_due', 'arrival_deadline', 'arrive_by',
                   'arrival_due', 'latest_receive_at', 'latest_arrival_at', 'latest_at', 'expires_at',
                   'expire_at', 'goods_deadline', 'receive_at')
# 期望档期/启柜时刻的常见叫法；归一化为 slot_at。
SLOT_AT_FIELDS = ('slot_at', 'slot_start_at', 'slot_start', 'schedule_start_at', 'scheduled_start_at',
                  'scheduled_at', 'appointment_at', 'plan_start_at', 'booking_at', 'start_at', 'open_at',
                  'opening_at', 'begin_at', 'start')
# 显式要求签发档期/占盘的开关字段。
BOOKING_FLAG_FIELDS = ('book', 'booking', 'reserve', 'reservation', 'pre_reserve', 'early_reserve',
                       'issue_slot', 'issue_order', 'issue_booking', 'commit_slot')

# 交还类反馈的 kind 别名，统一映射到 return 语义。
RETURN_KINDS = frozenset({
    'return', 'returned', 'return_trays', 'tray_return', 'handover', 'hand_over',
    'release', 'give_back', 'giveback', 'checked_return', 'checkin_return', 'swap_return',
})
# 接单/确认类反馈；签发即占盘，确认动作只留痕，不重复扣盘。
CONFIRM_KINDS = frozenset({'acknowledge', 'confirm', 'confirmed', 'accept', 'accepted', 'checkin', 'check_in'})

ADJUDICATION_IMMEDIATE = 'immediate'
ADJUDICATION_EARLY_SANITATION = 'early_sanitation'
ADJUDICATION_FUTURE_SLOT = 'future_slot'

REJECT_TRAY_CAPACITY = 'tray_capacity_occupied'
REJECT_DEADLINE = 'slot_after_receive_deadline'
REJECT_SANITATION_DEADLINE = 'sanitation_after_receive_deadline'


def _first_present(raw, fields):
    for name in fields:
        if name in raw and raw[name] is not None:
            return name, raw[name]
    return None, None


def _optional_epoch(raw, fields, label):
    name, value = _first_present(raw, fields)
    if value is None:
        return None
    if type(value) is not int:
        raise Problem('invalid_integer', f'{label} must be an integer Unix epoch second', 422)
    return whole(value, label, 0, 9_007_199_254_740_991)


def read_booking_context(raw, shift):
    """Validate booking fields on the raw query and canonicalize them into ``shift``.

    The recommendation dict only keeps whitelisted keys; this function is the
    single place where the business vocabulary of order numbers, receipt
    deadlines and appointment starts is accepted.
    """
    order_field, order_value = _first_present(raw, ORDER_ID_FIELDS)
    if order_value is not None:
        shift['order_id'] = key(order_value, 'order_id', 120)
    deadline = _optional_epoch(raw, DEADLINE_FIELDS, 'receive_deadline')
    if deadline is not None:
        shift['receive_deadline'] = deadline
    slot_at = _optional_epoch(raw, SLOT_AT_FIELDS, 'slot_at')
    if slot_at is not None:
        shift['slot_at'] = slot_at
    flag_name, flag_value = _first_present(raw, BOOKING_FLAG_FIELDS)
    if flag_value is not None:
        if type(flag_value) is not bool:
            raise Problem('invalid_boolean', f'{flag_name} must be a boolean', 422)
        shift['booking_flag'] = flag_value
    return shift


def booking_active(shift):
    """A request enters slot issuance when it carries order/schedule intent."""
    return bool(shift.get('order_id') or shift.get('receive_deadline') is not None
                or shift.get('slot_at') is not None or shift.get('booking_flag'))


@dataclass(frozen=True)
class SlotBookingContext:
    order_id: str
    receive_deadline: int | None
    slot_at: int | None

    @classmethod
    def from_shift(cls, shift, request_id):
        order_id = shift.get('order_id') or request_id
        return cls(order_id=order_id,
                   receive_deadline=shift.get('receive_deadline'),
                   slot_at=shift.get('slot_at'))

    def spec(self, shift):
        # Business parameters that define the same order; request_id is
        # deliberately excluded so a retry with a fresh request number still
        # replays the original schedule.
        return {
            'order_id': self.order_id,
            'subject': shift.get('subject'),
            'scope': shift.get('scope', '*'),
            'text': shift.get('text'),
            'district': shift.get('district'),
            'category': shift.get('category'),
            'amount': shift.get('amount'),
            'limit': shift.get('limit'),
            'tray_count': shift.get('tray_count'),
            'receive_deadline': self.receive_deadline,
            'slot_at': self.slot_at,
        }


@dataclass(frozen=True)
class SlotAssignment:
    hold_id: str
    order_id: str
    cooler_code: str
    tray_sets: int
    issued_at: int
    start_at: int
    ready_at: int
    sanitation_until: int | None
    early_reserved: bool
    adjudication: str
    receive_deadline: int | None
    deadline_met: bool

    def describe(self):
        data = asdict(self)
        # 业务字段别名，便于值班端与回读断言按不同命名读取。
        data['cabinet'] = self.cooler_code
        data['cooler'] = self.cooler_code
        data['start_time'] = self.start_at
        data['opening_at'] = self.start_at
        return data
