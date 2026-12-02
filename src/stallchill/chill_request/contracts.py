from dataclasses import dataclass
import unicodedata

from ..storage import Problem, key, whole


def fold(text):
    return unicodedata.normalize('NFKC', text).casefold()


@dataclass(frozen=True)
class ChillRequestLexeme:
    text: str
    start: int
    end: int


@dataclass(frozen=True)
class ChillRequestAlias:
    source: str
    target: str
    priority: int
    scope: str

    @classmethod
    def read(cls, locker_card_form):
        if not isinstance(locker_card_form, dict):
            raise Problem('invalid_alias', 'alias entries must be objects')
        source = ' '.join(fold(key(locker_card_form.get('source'), 'source')).split())
        tray_space_target = ' '.join(fold(key(locker_card_form.get('target'), 'target')).split())
        if source == tray_space_target:
            raise Problem('identity_alias', source)
        priority = whole(locker_card_form.get('priority', 0), 'priority', 0, 999)
        scope = key(locker_card_form.get('scope', '*'), 'scope')
        return cls(source, tray_space_target, priority, scope)


@dataclass(frozen=True)
class ChillRequestInquiry:
    text: str
    terms: tuple[str, ...]
    context_terms: tuple[str, ...]
    anchors: tuple[str, ...]
    excluded: tuple[str, ...]
    replacements: tuple[tuple[int, int, str], ...]
    edition: dict
    continuation: bool = False
