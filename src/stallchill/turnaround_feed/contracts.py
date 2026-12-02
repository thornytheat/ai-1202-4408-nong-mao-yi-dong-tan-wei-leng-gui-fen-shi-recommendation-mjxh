from dataclasses import dataclass

from ..storage import Problem, as_object, key, number, whole

LABEL = 'turnaround'
CURRENT = 'min'
LEGACY = 's'


@dataclass(frozen=True)
class TurnaroundFeedObservation:
    cooler_code: str
    sampled: int
    received: int
    schema: int
    unit: str
    value: float
    origin: str

    @classmethod
    def read(cls, raw):
        cabinet_catalog_row = as_object(raw, 'observation')
        if cabinet_catalog_row.get('field') != LABEL:
            raise Problem('unknown_feature', LABEL)
        sampled = whole(cabinet_catalog_row.get('sampled'), 'sampled')
        received = whole(cabinet_catalog_row.get('received'), 'received')
        if received < sampled:
            raise Problem('observation_clock_order', 'received before sampling')
        unit = key(cabinet_catalog_row.get('unit'), 'unit')
        schema = whole(cabinet_catalog_row.get('schema'), 'schema', 1, 100)
        circulation_value = number(cabinet_catalog_row.get('value'), 'value')
        return cls(key(cabinet_catalog_row.get('identifier'), 'identifier'), sampled, received,
                   schema, unit, circulation_value, key(cabinet_catalog_row.get('origin'), 'origin'))

    @property
    def unique_key(self):
        return self.cooler_code, self.sampled, self.received, self.schema, self.origin


@dataclass(frozen=True)
class TurnaroundFeedFeature:
    value: float
    source: str
    age: int | None
    reason: str | None
    observations: tuple[tuple[str, int], ...] = ()

    def describe(self):
        return {'field': LABEL, 'value': self.value, 'unit': CURRENT, 'source': self.source,
                'age': self.age, 'reason': self.reason, 'observations': self.observations}
