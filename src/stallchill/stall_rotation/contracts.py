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

    def describe(self):
        cooler_record = self.candidate.entry
        return {'identifier': cooler_record.cooler_code, 'title': cooler_record.locker_caption, 'source': cooler_record.source,
                'district': cooler_record.trading_sector, 'category': cooler_record.temperature_zone, 'quantity': self.quantity,
                'reason': self.reason, 'capacity': cooler_record.free_tray_sets, 'tray_count': cooler_record.isolated_trays,
                'until': cooler_record.trading_until, 'signals': self.candidate.feature.describe(),
                'retrieval': self.candidate.match.describe()}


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
