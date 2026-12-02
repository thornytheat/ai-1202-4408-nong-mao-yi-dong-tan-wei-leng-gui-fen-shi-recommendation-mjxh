from dataclasses import dataclass

from ..storage import Problem, as_object, key, many, number, whole

MEASURE = 'tray_count'


def words(cabinet_catalog_row, field, default=None):
    supplied = cabinet_catalog_row.get(field, [] if default is None else default)
    return tuple(sorted({key(circulation_value, field) for circulation_value in many(supplied, field, 64)}))


@dataclass(frozen=True)
class MarketCoolersEntry:
    cooler_code: str
    locker_caption: str
    handling_notes: str
    source: str
    trading_sector: str
    temperature_zone: str
    temperature_markers: tuple[str, ...]
    operator_groups: tuple[str, ...]
    trading_from: int
    trading_until: int
    free_tray_sets: int
    isolated_trays: float
    planned_turnaround: float
    clean_grade: float
    sanitation_flags: tuple[str, ...]
    market_coordinator: str
    sanitation_seconds: int | None = None

    @classmethod
    def read(cls, raw):
        cabinet_catalog_row = as_object(raw, 'catalog entry')
        opens = whole(cabinet_catalog_row.get('opens'), 'opens')
        closes = whole(cabinet_catalog_row.get('closes'), 'closes')
        if closes <= opens:
            raise Problem('invalid_window', 'entry closes must be after opens')
        sanitation_seconds = None
        if 'sanitation_seconds' in cabinet_catalog_row:
            sanitation_seconds = whole(cabinet_catalog_row['sanitation_seconds'], 'sanitation_seconds', 0, 2_592_000)
        else:
            for minutes_field in ('sanitation_minutes', 'disinfection_minutes', 'disinfect_minutes',
                                  'cleaning_minutes', 'sanitize_minutes'):
                if minutes_field in cabinet_catalog_row:
                    sanitation_seconds = int(round(number(cabinet_catalog_row[minutes_field], minutes_field, 0.0, 43200.0) * 60))
                    break
            for seconds_field in ('disinfection_seconds', 'disinfect_seconds', 'cleaning_seconds'):
                if seconds_field in cabinet_catalog_row:
                    sanitation_seconds = whole(cabinet_catalog_row[seconds_field], seconds_field, 0, 2_592_000)
                    break
        return cls(
            cooler_code=key(cabinet_catalog_row.get('identifier'), 'identifier'), locker_caption=key(cabinet_catalog_row.get('title'), 'title', 240),
            handling_notes=key(cabinet_catalog_row.get('detail'), 'detail', 3000), source=key(cabinet_catalog_row.get('source'), 'source'),
            trading_sector=key(cabinet_catalog_row.get('district'), 'district'), temperature_zone=key(cabinet_catalog_row.get('category'), 'category'),
            temperature_markers=words(cabinet_catalog_row, 'tags'), operator_groups=words(cabinet_catalog_row, 'audience', ['public']),
            trading_from=opens, trading_until=closes, free_tray_sets=whole(cabinet_catalog_row.get('capacity'), 'capacity', 0, 1_000_000),
            isolated_trays=number(cabinet_catalog_row.get(MEASURE), MEASURE), planned_turnaround=number(cabinet_catalog_row.get('fallback'), 'fallback'),
            clean_grade=number(cabinet_catalog_row.get('quality'), 'quality', 0.0, 1.0), sanitation_flags=words(cabinet_catalog_row, 'flags'),
            market_coordinator=key(cabinet_catalog_row.get('partner', cabinet_catalog_row.get('source')), 'partner'),
            sanitation_seconds=sanitation_seconds,
        )

    @classmethod
    def from_snapshot(cls, cabinet_catalog_row):
        return cls(**(cabinet_catalog_row | {field: tuple(cabinet_catalog_row[field]) for field in ('temperature_markers', 'operator_groups', 'sanitation_flags')}))


@dataclass(frozen=True)
class MarketCoolersChange:
    row: int
    cooler_code: str
    sequence: int
    entry: MarketCoolersEntry | None
