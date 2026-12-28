"""Setting names: ``ONCUE_<X>``, with the pre-rebrand ``SALES_COPILOT_<X>`` read for one release."""

from __future__ import annotations

import logging
import os
from collections.abc import Callable

logger = logging.getLogger(__name__)
_warned: set[str] = set()


def env_name(new: str, read: Callable[[str], str | None] = os.environ.get) -> str:
    """``new`` (``ONCUE_<X>``), or ``SALES_COPILOT_<X>`` when only that one is filled (logged once).

    ``read`` looks a name up (pass ``read_env_value`` to include ``.env``); empty counts as not set.
    """
    old = "SALES_COPILOT_" + new.removeprefix("ONCUE_")
    if read(new) or not read(old):
        return new
    if old not in _warned:
        _warned.add(old)
        logger.warning("%s is deprecated and stops working in the next release; rename it to %s", old, new)
    return old
