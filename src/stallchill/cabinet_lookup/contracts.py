from dataclasses import dataclass, field
from math import isfinite


@dataclass(frozen=True)
class CabinetLookupMatch:
    cooler_code: str
    strengths: tuple[tuple[str, float], ...]
    relevance: float
    coverage: float

    def describe(self):
        return {'relevance': round(self.relevance, 8), 'coverage': round(self.coverage, 6),
                'channels': {cooler_name: round(circulation_value, 6) for cooler_name, circulation_value in self.strengths}}


@dataclass(frozen=True)
class CabinetLookupRetrieval:
    matches: tuple[CabinetLookupMatch, ...]
    context_key: str
    channels: dict[str, int]
    reason: str | None
    diagnostics: dict = field(default_factory=dict)


def valid_scores(scores, tray_space_permitted):
    return {cooler_reference: circulation_value for cooler_reference, circulation_value in scores.items() if cooler_reference in tray_space_permitted
            and isfinite(circulation_value) and circulation_value > 0}
