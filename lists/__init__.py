"""Cornell list-moderation runtime (OSDEV-3397).

Deliberately a self-contained package. The modules the older functions in this
repo share (`api_client.py`, `utils.py`, `app_plot.py`) are not imported here:
this stack ships its own image with its own explicit COPY, so a change to a
shared module cannot reach it without a deliberate rebuild.
"""

import json
import logging

_log = logging.getLogger("lists")


def emit(event: str, **fields) -> None:
    """Log one structured event as JSON, the shape OSDEV-3398 consumes."""
    _log.info(json.dumps({"event": event, **fields}, ensure_ascii=False))
