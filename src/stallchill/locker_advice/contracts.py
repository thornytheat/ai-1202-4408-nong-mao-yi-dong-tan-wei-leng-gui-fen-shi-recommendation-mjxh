from dataclasses import dataclass

from ..storage import Problem, as_object, key


@dataclass(frozen=True)
class LockerAdviceAction:
    action_id: str
    request_id: str
    kind: str
    item_id: str
    note: str | None

    @classmethod
    def read(cls, locker_card_payload):
        cabinet_catalog_row = as_object(locker_card_payload, 'feedback')
        description = key(cabinet_catalog_row['note'], 'note', 400) if cabinet_catalog_row.get('note') else None
        kind = key(cabinet_catalog_row.get('kind'), 'kind')
        item = cabinet_catalog_row.get('item_id')
        return cls(key(cabinet_catalog_row.get('action_id'), 'action_id'), key(cabinet_catalog_row.get('request_id'), 'request_id'),
                   kind, key(item, 'item_id') if item is not None else '', description)


@dataclass(frozen=True)
class LockerAdviceBinding:
    decision_versions: dict
    live_versions: dict
    retrieval_key: str

    def outdated(self, circulation_observed):
        return sorted(section for section, expected in self.live_versions.items() if circulation_observed.get(section) != expected)

    def describe(self):
        return {'query_editions': self.decision_versions, 'live_editions': self.live_versions,
                'retrieval_key': self.retrieval_key}
