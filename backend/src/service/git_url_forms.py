"""Rewrite scp-style and bare ``host:path`` git remotes to ``https://`` URLs.

``git@github.com:org/repo.git`` and ``github.com:org/repo.git`` are the forms
hosting sites show for SSH clones. ``validate_git_url`` only understands URLs
with a scheme, so it rewrites these two spellings first and then runs every
existing check on the result. The rewritten string is what gets validated and
what gets cloned; git's own scp parser never sees the original.

The rewrite is syntax only and deliberately narrow. The pattern is ASCII-only
(no ``\\s``, ``\\w`` or ``.``, which are Unicode-aware or match anything) and is
applied with ``fullmatch`` (``$`` would accept a trailing newline). The host is
a plain dotted name, the user name is discarded, and the path cannot hold
``? # % \\ @ :``, whitespace or control characters. So the authority of the
output is the matched host and nothing else, and ``urlparse`` and git read it
the same way. Anything that does not match is returned unchanged and is refused
by the existing scheme check, exactly as before.
"""

import re

_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?"

_SCP_FORM = re.compile(
    r"(?:[A-Za-z0-9][A-Za-z0-9._-]*@)?"  # optional user, dropped from the output
    rf"(?P<host>{_LABEL}(?:\.{_LABEL})+)"  # dotted host: at least one dot
    r":"
    r"(?!\d+(?:/|$))"  # "host:22/path" is a port, not a path
    r"(?P<path>[A-Za-z0-9._~][A-Za-z0-9._~/+-]*)"
)


def normalize_git_url(candidate: str) -> str:
    """Return ``https://host/path`` for an scp-style or bare ``host:path`` remote.

    Never raises. Any other input, including a string that merely resembles
    these forms, is returned unchanged.
    """
    match = _SCP_FORM.fullmatch(candidate)
    if match is None:
        return candidate
    path = match.group("path")
    # "." and ".." segments and empty segments are not repository paths.
    if any(segment in ("", ".", "..") for segment in path.split("/")):
        return candidate
    return f"https://{match.group('host')}/{path}"
