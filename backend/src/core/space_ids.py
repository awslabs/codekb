"""Shape of a space id.

Every id CodeKB generates is lowercase letters, digits and dashes, at most 63
characters (a slug of at most 54 characters, then ``-`` and 8 hex digits). An
id with no usable characters in its name starts with ``-``, so a leading dash
is valid. Input outside this set is rejected, not rewritten, so two different
inputs never map to the same id.
"""

import re

SPACE_ID_PATTERN = re.compile(r"[a-z0-9-]{1,63}")


def is_valid_space_id(value: object) -> bool:
    """Return True if ``value`` is a string of the form CodeKB generates."""
    return isinstance(value, str) and SPACE_ID_PATTERN.fullmatch(value) is not None
