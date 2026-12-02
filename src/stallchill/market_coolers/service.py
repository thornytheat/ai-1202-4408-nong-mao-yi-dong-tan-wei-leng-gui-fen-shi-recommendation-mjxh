from ..read_catalog import SnapshotReaders
from ..storage import Problem, key, whole
from .changes import consolidate, restore_heads, visible_entries


class MarketCoolersCatalog:
    def __init__(self):
        self.snapshots = SnapshotReaders(visible_entries)

    def stage(self, cabinet_catalog_transaction, locker_card_form):
        batch = key(locker_card_form.get('draft'),'draft')
        cursor = whole(locker_card_form.get('expected_generation'),'expected_generation')
        live = cabinet_catalog_transaction.edition('catalog')
        base = live if live.generation == cursor else cabinet_catalog_transaction.edition('catalog',generation=cursor)
        if cursor and not base.generation:
            raise Problem('unknown_generation',str(cursor),404)
        if live.generation != cursor:
            exists = cabinet_catalog_transaction.sql.execute('SELECT 1 FROM drafts WHERE draft_id=?',(batch,)).fetchone()
            if not exists:
                raise Problem('stale_generation',f'catalog head is {live.generation}',409)
        amended, refused, good = consolidate(locker_card_form.get('changes'),base.value or {})
        cabinet_catalog_transaction.draft(batch,cursor,{'snapshot':amended,'updates':good,'refused':refused})
        return {'draft':batch,'base':cursor,'updated':good,'rejected':refused}

    def publish(self, cabinet_catalog_transaction, locker_card_form):
        report = {'draft':key(locker_card_form.get('draft'),'draft')}
        starts = whole(locker_card_form.get('effective_at'),'effective_at')
        key_ = report['draft']
        parent, staged, publication = cabinet_catalog_transaction.prepared(key_)
        if publication:
            sanitation_current = cabinet_catalog_transaction.edition('catalog',generation=publication)
        elif staged['updates']:
            sanitation_current = cabinet_catalog_transaction.append('catalog',parent,starts,staged['snapshot'])
            cabinet_catalog_transaction.mark_promoted(key_,sanitation_current.generation)
        else:
            raise Problem('no_catalog_changes','no entry was accepted for publication',409)
        if sanitation_current.starts != starts:
            raise Problem('publication_conflict',key_,409)
        report['edition'] = sanitation_current.marker
        return report

    def restore(self, cabinet_catalog_transaction, locker_card_form):
        desired = whole(locker_card_form.get('target_generation'), 'target_generation', 1)
        baseline = cabinet_catalog_transaction.edition('catalog', generation=desired)
        if baseline.generation == 0:
            raise Problem('unknown_generation', str(desired), 404)
        latest = cabinet_catalog_transaction.edition('catalog')
        head = restore_heads(baseline.value, latest.value)
        cabinet_catalog_edition = cabinet_catalog_transaction.append('catalog', locker_card_form.get('expected_generation'), locker_card_form.get('effective_at'), head)
        return {'restored_from': desired, 'edition': cabinet_catalog_edition.marker}

    def at(self, cabinet_catalog_transaction, at):
        cabinet_catalog_version = cabinet_catalog_transaction.edition('catalog', at=at)
        return cabinet_catalog_version.marker, self.snapshots.load(cabinet_catalog_version)
