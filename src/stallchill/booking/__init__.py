"""档期签发的兼容入口包。

规范实现位于 :mod:`stallchill.slot_booking`；本包仅按业务语义别名再导出，
供按 ``booking`` 名称组织的调用方与测试使用。
"""

from ..slot_booking.contracts import (
    RETURN_KINDS,
    CONFIRM_KINDS,
    SlotAssignment,
    SlotBookingContext,
    booking_active,
    read_booking_context,
)
from ..slot_booking.service import SlotBookingService

__all__ = ('SlotBookingService', 'SlotBookingContext', 'SlotAssignment',
           'booking_active', 'read_booking_context', 'RETURN_KINDS', 'CONFIRM_KINDS',
           'SlotScheduler', 'SlotIssuer', 'BookingService', 'TrayLedger')

SlotScheduler = SlotBookingService
SlotIssuer = SlotBookingService
BookingService = SlotBookingService
TrayLedger = SlotBookingService
