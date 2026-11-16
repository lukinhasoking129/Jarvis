"""Owner-thread completion inbox; notifications never contain private answer text."""
from __future__ import annotations
from collections import deque
import time


class CompletionNotices:
    def __init__(self, limit=50, clock=time.monotonic):
        self.items = deque(maxlen=limit)
        self._seen = deque(maxlen=200)
        self.clock = clock

    def record(self, event_id, title, *, success=True):
        if event_id in self._seen:
            return None
        self._seen.append(event_id)
        item = {"id": str(event_id), "title": str(title)[:160],
                "success": bool(success), "at": self.clock()}
        self.items.appendleft(item)
        return dict(item)

    def snapshot(self):
        return [dict(item) for item in self.items]


def publish_notice(app, event_id, title, *, success=True):
    """Record in every mode; only a silent visible-Compacto popup may surface it.

    Generic caller titles only: no answer, artifact path or private body. Never use
    OS/tray notifications, whose sound policy is outside this application's control.
    """
    notices = getattr(app, "completion_notices", None)
    if notices is None:
        return None
    item = notices.record(event_id, title, success=success)
    if item is None:
        return None
    from compact_popup import dismiss, eligible, show_notice
    if eligible(app):
        show_notice(app, item)
    elif not eligible(app, compact_only=False):
        dismiss(app)
    else:
        dismiss(app, compact_only=True)
    return item
