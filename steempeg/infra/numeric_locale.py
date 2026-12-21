"""Process-wide numeric locale required by libmpv."""

from __future__ import annotations

import locale
import os


def configure_numeric_locale() -> bool:
    """Use dot-separated numbers before Qt or libmpv is imported.

    The Linux portable launcher can be started directly, without the desktop
    entry that supplies ``LC_NUMERIC=C``.  Updating both the environment and
    the active C locale covers native libraries and child processes.
    """

    os.environ.setdefault("LC_NUMERIC", "C")
    try:
        locale.setlocale(locale.LC_NUMERIC, "C")
    except locale.Error:
        return False
    return True
