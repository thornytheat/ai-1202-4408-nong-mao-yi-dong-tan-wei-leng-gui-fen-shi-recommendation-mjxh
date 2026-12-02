from collections import defaultdict
from dataclasses import asdict

from ..storage import Problem, as_object, key, many, whole
from .contracts import MarketCoolersChange, MarketCoolersEntry


def change_feed(cabinet_catalog_rows):
    accepted = defaultdict(list)
    locker_card_rejects = []
    for line, raw in enumerate(many(cabinet_catalog_rows, 'changes'), 1):
        try:
            cabinet_catalog_row = as_object(raw, 'change')
            cooler_reference = key(cabinet_catalog_row.get('identifier'), 'identifier')
            operation = cabinet_catalog_row.get('operation')
            sequence = whole(cabinet_catalog_row.get('sequence'), 'sequence', 1)
            if operation not in ('upsert', 'withdraw'):
                raise Problem('bad_operation', 'use upsert or withdraw')
            cooler = MarketCoolersEntry.read(cabinet_catalog_row) if operation == 'upsert' else None
            accepted[cooler_reference].append(MarketCoolersChange(line, cooler_reference, sequence, cooler))
        except Problem as error:
            locker_card_rejects.append({'row': line, 'reason': error.code})
    return accepted, locker_card_rejects


def consolidate(cabinet_catalog_rows, cabinet_catalog_previous):
    accepted, quarantined = change_feed(cabinet_catalog_rows)
    latest = cabinet_catalog_previous.copy()
    revised = set()
    for cooler_ref, incoming in accepted.items():
        maximum = max(delta.sequence for delta in incoming)
        latest_rows = [delta for delta in incoming if delta.sequence == maximum]
        payload_groups = defaultdict(list)
        for delta in latest_rows:
            payload_groups[delta.entry].append(delta.row)
        if len(payload_groups) > 1:
            quarantined.extend(dict(row=delta.row, reason='conflicting_change') for delta in latest_rows)
            continue
        [[payload, occurrences]] = list(payload_groups.items())
        saved = cabinet_catalog_previous.get(cooler_ref)
        if saved is not None:
            checkpoint = saved['sequence']
            if maximum < checkpoint or (maximum == checkpoint and
                    payload != (MarketCoolersEntry.from_snapshot(saved['entry']) if saved['entry'] else None)):
                quarantined.append(dict(row=occurrences[0], reason='stale_row_sequence'))
                continue
            if maximum == checkpoint:
                continue
        latest[cooler_ref] = dict(sequence=maximum, entry=asdict(payload) if payload is not None else None)
        revised.add(cooler_ref)
    return latest, sorted(quarantined, key=lambda cabinet_catalog_row: cabinet_catalog_row['row']), sorted(revised)


def restore_heads(prior, latest):
    reset = {cooler_ref: dict(cabinet_catalog_row) for cooler_ref,cabinet_catalog_row in prior.items()}
    for cooler_ref, item in latest.items():
        content = reset.get(cooler_ref)
        if content is None:
            reset[cooler_ref] = {'sequence':item['sequence'],'entry':None}
        elif content['sequence'] < item['sequence']:
            content['sequence'] = item['sequence']
    return reset


def visible_entries(cabinet_catalog_version):
    source = cabinet_catalog_version.value or {}
    return tuple(MarketCoolersEntry.from_snapshot(item['entry']) for _, item in sorted(source.items()) if item['entry'] is not None)
