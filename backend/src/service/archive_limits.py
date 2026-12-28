"""Limits applied to uploaded archives, alongside the total-size limit."""


def check_entry_count(entry_count: int, max_entries: int) -> None:
    """Raise ``ValueError`` if an archive has more entries than ``max_entries``.

    A non-positive ``max_entries`` disables the check. The message is suitable
    for surfacing to the uploader.
    """
    if max_entries > 0 and entry_count > max_entries:
        raise ValueError(f"zip has {entry_count} entries, exceeding the {max_entries}-entry limit")
