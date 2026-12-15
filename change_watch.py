# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: Copyright (c) 2026 D-Net Lab <https://lab.dnet.live>
#
# Part of IAC (Integrated Agent Core), created and maintained by D-Net Lab.
# Attribution is required on redistribution; the D-Net Lab name is not
# licensed by Apache-2.0 (see TRADEMARKS.md).
"""The lab's one answer to "tell the page when something changed".

Operator rule, "no polling": new data gets sent in, a page never asks on a
timer. One process-wide watchdog observer (OS change notifications, started on
the first subscriber) plus in-process `notify()` for state that lives in
memory, fanned out as server-sent events with a 250 ms debounce. Every owner
registers its own roots and classifier here (agent_host for the agents, the
Aether server for its data store and log, the Dash for cards and its journal);
nobody keeps a watcher or a stream of their own.

If watchdog is missing a `degraded` event says so -- never a silent poll.
In-process notifications still flow without it.

One observer per process is a rule: anything that must ACT on a file change
(a pipeline's `file_change`, a place's keeper) uses `watch()` + `listen()`.

Events: `changed` {source, what, run}; `degraded` {message}; `ready` on connect.
"""

import json
import threading
from pathlib import Path


class ChangeWatch:
    DEBOUNCE = 0.25                 # a writer produces a burst of file events

    _shared = None
    _shared_lock = threading.Lock()

    @classmethod
    def shared(cls):
        with cls._shared_lock:
            if cls._shared is None:
                cls._shared = cls()
            return cls._shared

    def __init__(self):
        self._lock = threading.Lock()
        self._subs = []             # (queue, sources or None)
        self._roots = {}            # (source, root str) -> (classify, recursive)
        self._pending = {}          # (source, what, run) -> True, flushed by the timer
        self._timer = None
        self._observer = None
        self._scheduled = {}        # (source, root str) -> the observer's watch, for unwatch
        self._listeners = []        # (source, fn): in-process consumers, called at flush
        self.degraded = ""

    # -- owners ------------------------------------------------------------

    def watch(self, source, root, classify, recursive=True):
        """Watch `root` for `source`. `classify(path) -> (what, run) | None`
        picks the files that matter. Idempotent per (source, root)."""
        root = Path(root)
        key = (source, str(root.resolve()))
        with self._lock:
            if key in self._roots:
                return
            self._roots[key] = (classify, recursive)
            if self._observer is not None:
                self._schedule(key)

    def listen(self, source, fn):
        """Call `fn(what, run)` (on the flush timer's thread, so it must be quick
        and must not raise) whenever `source` changes. For an owner that acts on
        a change rather than showing it: it needs the one observer too, and
        asking for a second observer is the miss this exists to prevent."""
        with self._lock:
            self._listeners.append((source, fn))
            if self._observer is None and not self.degraded:
                self._start()
        return fn

    def forget(self, source):
        """Drop every root and listener `source` registered, so an owner that
        re-reads its configuration can register afresh."""
        with self._lock:
            self._listeners = [l for l in self._listeners if l[0] != source]
            for key in [k for k in self._roots if k[0] == source]:
                self._roots.pop(key, None)
                w = self._scheduled.pop(key, None)
                if w is not None and self._observer is not None:
                    try:
                        self._observer.unschedule(w)
                    except Exception:
                        pass

    def notify(self, source, what, run=None):
        """For state that changes in this process and has no file to watch."""
        self._note((source, what, run))

    # -- subscribers -------------------------------------------------------

    def subscribe(self, sources=None):
        import queue
        q = queue.Queue()
        with self._lock:
            self._subs.append((q, set(sources) if sources else None))
            if self._observer is None and not self.degraded:
                self._start()
        if self.degraded:
            q.put({"event": "degraded", "data": {"message": self.degraded}})
        return q

    def unsubscribe(self, q):
        with self._lock:
            self._subs = [s for s in self._subs if s[0] is not q]

    def sse(self, sources=None):
        """The one stream implementation: a Flask response of events."""
        import queue
        from flask import Response
        q = self.subscribe(sources)

        def stream():
            try:
                yield "retry: 3000\nevent: ready\ndata: {}\n\n"
                while True:
                    try:
                        m = q.get(timeout=25)
                    except queue.Empty:
                        yield ": keepalive\n\n"      # holds the connection; carries no data
                        continue
                    yield "event: %s\ndata: %s\n\n" % (m["event"], json.dumps(m["data"]))
            finally:
                self.unsubscribe(q)

        return Response(stream(), mimetype="text/event-stream",
                        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    # -- internals ---------------------------------------------------------

    def _start(self):
        try:
            from watchdog.observers import Observer
        except ImportError:
            self.degraded = ("Live updates are off: the watchdog package is not installed "
                             "(pip install watchdog), so this page will not refresh by itself. "
                             "Reload it to see changes.")
            return
        try:
            obs = Observer()
            obs.daemon = True
            obs.start()
            self._observer = obs
            for key in list(self._roots):
                self._schedule(key)
        except Exception as e:
            self._observer = None
            self.degraded = "Live updates are off: could not watch files (%s)." % e

    def _schedule(self, key):
        from watchdog.events import FileSystemEventHandler
        source, root = key
        classify, recursive = self._roots[key]
        watch = self

        class _Touched(FileSystemEventHandler):
            def on_any_event(self, event):
                for path in (getattr(event, "src_path", None), getattr(event, "dest_path", None)):
                    if not path:
                        continue
                    try:
                        hit = classify(Path(path))
                    except Exception:
                        hit = None
                    if hit:
                        watch._note((source, hit[0], hit[1]))

        try:
            # Folders, not files: atomic saves replace the file and a watch on
            # the old one would go quiet.
            Path(root).mkdir(parents=True, exist_ok=True)
            self._scheduled[key] = self._observer.schedule(_Touched(), root, recursive=recursive)
        except Exception as e:
            self.degraded = "Live updates are off: could not watch %s (%s)." % (root, e)

    def _note(self, hit):
        with self._lock:
            self._pending[hit] = True
            if self._timer is None:
                self._timer = threading.Timer(self.DEBOUNCE, self._flush)
                self._timer.daemon = True
                self._timer.start()

    def _flush(self):
        with self._lock:
            pending, self._pending, self._timer = self._pending, {}, None
            subs = list(self._subs)
            listeners = list(self._listeners)
        for source, what, run in pending:
            for src, fn in listeners:
                if src == source:
                    try:
                        fn(what, run)
                    except Exception:
                        pass
            msg = {"event": "changed", "data": {"source": source, "what": what, "run": run}}
            for q, wanted in subs:
                if wanted is None or source in wanted:
                    q.put(msg)


def blueprint():
    """GET /api/changes?source=a,b -- every host mounts this one route."""
    from flask import Blueprint, request
    bp = Blueprint("changes", __name__)

    @bp.get("/api/changes")
    def changes():
        wanted = [s for s in (request.args.get("source") or "").split(",") if s]
        return ChangeWatch.shared().sse(wanted or None)

    return bp
