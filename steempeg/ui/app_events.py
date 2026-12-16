"""Share one Qt → Python callback between long-lived application filters.

Qt sends WindowBlocked and WindowUnblocked to every child in the shell on
each modal transition. Calling every Python input filter for each of those
widgets made even an already prepared dialog slow to show and hide.
"""
from weakref import ref

from PySide6.QtCore import QEvent, QObject
from shiboken6 import isValid


class _AppEvents(QObject):
    def __init__(self, app):
        super().__init__(app)
        self.routes = {}
        app.installEventFilter(self)

    def eventFilter(self, watched, event):  # noqa: N802
        # Immutable snapshots allow handlers to open nested dialogs.
        for handle in self.routes.get(event.type(), ()):
            listener = handle()
            if listener is not None and isValid(listener) and listener.eventFilter(watched, event):
                return True
        return False


def remove_app_filter(app, listener: QObject) -> None:
    router = getattr(app, "_steempeg_app_events", None)
    if router is None:
        return
    for kind, handles in tuple(router.routes.items()):
        keep = tuple(
            h for h in handles
            if (obj := h()) is not None and obj is not listener and isValid(obj)
        )
        if keep:
            router.routes[kind] = keep
        else:
            del router.routes[kind]


def install_app_filter(app, listener: QObject, *kinds: QEvent.Type) -> None:
    """Deliver just these events in Qt's most-recent-filter-first order."""
    router = getattr(app, "_steempeg_app_events", None)
    if router is None:
        router = app._steempeg_app_events = _AppEvents(app)
    else:
        remove_app_filter(app, listener)
    handle = ref(listener)
    for kind in kinds:
        router.routes[kind] = (handle, *router.routes.get(kind, ()))
