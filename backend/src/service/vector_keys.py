"""Helpers for vector-store keys.

A vector is keyed by its space-qualified component id, ``<space_id>::<local_id>``
(see ``SPACE_SEP`` in ``src.core.models``). The write and delete paths already work
on keys of one space; the read path uses this check to stay consistent with them.
"""

from ..core.models import SPACE_SEP


def vector_key_in_space(space_id: str, key: object) -> bool:
    """Return True when ``key`` is a vector key that belongs to ``space_id``."""
    return isinstance(key, str) and key.startswith(f"{space_id}{SPACE_SEP}")
