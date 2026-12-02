from .history import freshness, partition_observations, reconcile, select, selection_counts


class TurnaroundFeedObservations:
    def __init__(self, settings):
        self.settings = settings

    def append(self, cabinet_catalog_transaction, locker_card_form):
        latest = cabinet_catalog_transaction.edition('observations')
        cabinet_catalog_rows, locker_card_rejects = reconcile(latest.value or (), locker_card_form.get('rows'))
        actual = cabinet_catalog_transaction.append('observations', locker_card_form.get('expected_generation'), locker_card_form.get('effective_at'), cabinet_catalog_rows)
        return {'edition': actual.marker, 'stored': len(cabinet_catalog_rows), 'rejected': locker_card_rejects}

    def at(self, cabinet_catalog_transaction, cooler_entries, as_of):
        published = cabinet_catalog_transaction.edition('observations', at=as_of)
        grouped = partition_observations(published, cooler_entries)
        values = {}
        for item in cooler_entries:
            series = grouped[item.cooler_code]
            values[item.cooler_code] = select(series, as_of, item.planned_turnaround, self.settings)
        return published.marker, values
