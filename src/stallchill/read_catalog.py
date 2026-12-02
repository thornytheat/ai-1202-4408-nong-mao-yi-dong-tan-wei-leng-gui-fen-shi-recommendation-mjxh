from collections import OrderedDict
from threading import RLock


class SnapshotReaders:
    def __init__(self, decode, limit=12):
        self._decode = decode
        self._limit = limit
        self._lock = RLock()
        self._recent = OrderedDict()

    def load(self, cabinet_catalog_edition):
        identity = cabinet_catalog_edition.generation, cabinet_catalog_edition.digest
        with self._lock:
            if identity in self._recent:
                self._recent.move_to_end(identity)
                return self._recent[identity]
        cooler_entries = self._decode(cabinet_catalog_edition)
        with self._lock:
            self._recent[identity] = cooler_entries
            self._recent.move_to_end(identity)
            while len(self._recent) > self._limit:
                self._recent.popitem(last=False)
        return cooler_entries
