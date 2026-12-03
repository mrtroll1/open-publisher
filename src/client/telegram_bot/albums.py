"""An album (several photos sent at once) arrives as separate messages that share media_group_id.

The first message waits for the rest and gets them all; the others get nothing —
so the album is handled once, as one document.
"""

from __future__ import annotations

import asyncio

ALBUM_WAIT_SECONDS = 1.5  # Telegram delivers the parts of an album within a fraction of a second

_pending: dict[str, list] = {}


async def gather_album(message) -> list:
    """The messages to handle now: the whole album for its first message, [] for the rest."""
    group = message.media_group_id
    if not group:
        return [message]
    key = f"{message.chat.id}:{group}"
    if key in _pending:
        _pending[key].append(message)
        return []
    _pending[key] = [message]
    await asyncio.sleep(ALBUM_WAIT_SECONDS)
    return sorted(_pending.pop(key), key=lambda m: m.message_id)
