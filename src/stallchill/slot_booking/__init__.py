"""冷柜档期签发与托盘占用裁决。

推荐入口（``ChillDesk.search``）在原有分时推荐之上，按收货时限与柜子实时
可用情况裁定每条推荐档期能否提前占盘：

* ``slot_holds`` 记录已签发档期占用的托盘集合，``confirmed`` 状态的占用
  在交还前对其他单号不可再分；
* ``cabinet_returns`` 以第一次交还反馈为锚点记录消毒区间，同一
  ``action_id`` 的重试走动作幂等，不会重写锚点、不延长等待；
* 消毒未结束的柜子最早启柜时刻为 ``sanitation_end``，只有该时刻不晚于
  收货时限时才允许提前占盘，否则该档期被拒绝并给出原因。
"""

from .contracts import SlotBookingContext, SlotAssignment
from .service import SlotBookingService

__all__ = ('SlotBookingContext', 'SlotAssignment', 'SlotBookingService')
