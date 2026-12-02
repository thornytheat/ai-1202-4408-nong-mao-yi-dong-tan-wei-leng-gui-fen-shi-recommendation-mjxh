from dataclasses import dataclass

from ..storage import Problem, as_object, key, many, number, whole


@dataclass(frozen=True)
class TemperatureSlotsGate:
    selector: str
    subject: str
    kind: str
    trading_from: int
    trading_until: int
    reason: str

    @classmethod
    def read(cls, raw):
        cabinet_catalog_row = as_object(raw, 'restriction')
        selector = cabinet_catalog_row.get('selector')
        kind = cabinet_catalog_row.get('kind')
        if selector not in ('identifier', 'source', 'district', 'category', 'audience'):
            raise Problem('unknown_selector', 'restriction selector is not recognized')
        if (kind not in ('suspend', 'allow') or (selector == 'audience') != (kind == 'allow')):
            raise Problem('unknown_rule', 'allow rules require audience and suspension requires a catalog selector')
        opens = whole(cabinet_catalog_row.get('opens'), 'opens')
        closes = whole(cabinet_catalog_row.get('closes'), 'closes')
        if opens >= closes:
            raise Problem('invalid_window', 'restriction must have a positive interval')
        return cls(selector, key(cabinet_catalog_row.get('subject'), 'subject'), kind, opens, closes,
                   key(cabinet_catalog_row.get('reason'), 'reason'))


@dataclass(frozen=True)
class TemperatureSlotsDemand:
    trading_sector: str | None
    temperature_zone: str | None
    amount: int
    isolated_trays: float | None
    actor: str

    @classmethod
    def read(cls, raw, keeper):
        district = key(raw['district'], 'district') if 'district' in raw else None
        category = key(raw['category'], 'category') if 'category' in raw else None
        amount = whole(raw.get('amount', 1), 'amount', 1, 100_000)
        measure = number(raw['tray_count'], 'tray_count') if 'tray_count' in raw else None
        return cls(district, category, amount, measure, keeper)


@dataclass(frozen=True)
class TemperatureSlotsReview:
    accepted: tuple
    reasons: dict[str, int]
    edition: dict
