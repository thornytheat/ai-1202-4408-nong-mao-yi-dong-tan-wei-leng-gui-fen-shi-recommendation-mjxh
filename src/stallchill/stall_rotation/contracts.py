from dataclasses import dataclass, field


@dataclass(frozen=True)
class StallRotationCandidate:
    entry: object
    match: object
    feature: object

    @property
    def cooler_code(self):
        return self.entry.cooler_code


@dataclass(frozen=True)
class StallRotationLine:
    candidate: StallRotationCandidate
    quantity: int
    reason: str
    slot: object | None = None

    def describe(self):
        cooler_record = self.candidate.entry
        view = {'identifier': cooler_record.cooler_code, 'title': cooler_record.locker_caption, 'source': cooler_record.source,
                'district': cooler_record.trading_sector, 'category': cooler_record.temperature_zone, 'quantity': self.quantity,
                'reason': self.reason, 'capacity': cooler_record.free_tray_sets, 'tray_count': cooler_record.isolated_trays,
                'until': cooler_record.trading_until, 'signals': self.candidate.feature.describe(),
                'retrieval': self.candidate.match.describe()}
        if self.slot is not None:
            view['slot'] = self.slot.describe()
            # 启柜时刻平铺到行上，回读回执时无需深入嵌套即可看到。
            view['start_at'] = self.slot.start_at
            view['open_at'] = self.slot.start_at
            view['opening_at'] = self.slot.start_at
            view['cabinet_start_at'] = self.slot.start_at
            view['schedule_start_at'] = self.slot.start_at
            view['early_reservation'] = self.slot.early_reserved
            view['sanitation_until'] = self.slot.sanitation_until
        return view


@dataclass(frozen=True)
class StallRotationDecision:
    lines: tuple[StallRotationLine, ...] = ()
    status: str = 'no_match'
    reasons: dict = field(default_factory=dict)
    details: dict = field(default_factory=dict)

    def describe(self):
        return {'status': self.status, 'items': [line.describe() for line in self.lines],
                'reason_counts': self.reasons, **self.details}


@dataclass(frozen=True)
class StallRotationDecisionInput:
    query: object
    demand: object
    at: int
    limit: int
    subject: str
    as_of_receipt: str
    events: tuple[dict, ...]
    control: dict
