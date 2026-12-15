# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: Copyright (c) 2026 D-Net Lab <https://lab.dnet.live>
#
# Part of IAC (Integrated Agent Core), created and maintained by D-Net Lab.
# Attribution is required on redistribution; the D-Net Lab name is not
# licensed by Apache-2.0 (see TRADEMARKS.md).
"""
workspace/stage.py -- Safe human/AI co-editing for the Aether workspace.

THE GUARANTEE
-------------
Aether never writes your files. It writes a shadow copy under
`.aether/staged/`, and the real file is replaced only when you approve --
atomically, and only if the file has not changed underneath since Aether
started working on it.

That means you can keep the same file open in your own editor the whole time.
Your unsaved buffer cannot be clobbered, because nothing is touching the file
you are editing.

WHY BASE HASHES
---------------
The dangerous case in any co-editing setup is not "both wrote" -- it is "AI
read at T0, you edited at T1, AI wrote at T2 and silently erased T1". So every
staged change records the hash of the file as it was when Aether based its work
on it. At approval time that hash is re-checked against what is on disk. If it
moved, the change is refused as a conflict rather than applied.

Deletes are staged too, for the same reason: an unreviewed delete is the least
recoverable thing an agent can do.

MORE THAN ONE PROCESS
---------------------
An agent run is its own process (agent_host.py) and Aether is another, and both
must see ONE pending list. The index is therefore re-read whenever the file
changed on disk (one stat per call), and every change to it is made under a
file lock, re-read first -- so two writers cannot overwrite each other's
entries. Operations on workspace.* live in service.py; this module is
only the per-root engine.

LAYOUT
------
    <workspace>/.aether/staged/<relpath>      pending content
    <workspace>/.aether/staged.json           per-path metadata (+ .lock)
    <backup_dir>/<relpath>.<stamp>            pre-approval snapshot of yours

`backup_dir` is handed in by WorkspaceService so there is ONE backup tree
(Aether/.aether/backups/<root>/); standing alone, a stage keeps its own under
<workspace>/.aether/backups.
"""

import difflib
import hashlib
import json
import logging
import os
import shutil
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

logger = logging.getLogger("AetherWorkspace")

STAGE_DIRNAME = ".aether"
NEW_FILE = "<new file>"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Conflict(Exception):
    """The real file changed after Aether based its edit on it."""


@contextmanager
def file_lock(path, wait: float = 10.0):
    """An exclusive OS lock on `path` for the length of the block.

    The same approach as the DNLAAS ledger's journal lock (ledger.py
    `_file_lock`), which is a method bound to a Ledger and so cannot be
    imported for another file. A lock not won in `wait` seconds is said, not
    silent, and the block runs anyway: a stuck lock must not freeze review.
    """
    path = Path(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(path, "a+b")
    except OSError as e:
        logger.warning("Cannot open lock file %s (%s); continuing unlocked.", path, e)
        yield
        return
    locked = False
    try:
        deadline = time.time() + wait
        while not locked:
            try:
                if os.name == "nt":
                    import msvcrt
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
            except OSError:
                if time.time() > deadline:
                    logger.warning("Lock %s not acquired in %ss; continuing "
                                   "unlocked.", path, wait)
                    break
                time.sleep(0.01)
        yield
    finally:
        if locked:
            try:
                if os.name == "nt":
                    import msvcrt
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        fh.close()


class WorkspaceStage:
    """Staging area for edits to a workspace."""

    def __init__(self, workspace_dir, keep_backups: int = 5,
                 stage_new_files: bool = False, backup_dir=None):
        """
        stage_new_files:
            False (default) -- a file that does not exist yet is written
            straight through. There is no prior version to protect, and
            holding it back breaks the agent: it writes hello.py, then
            `sys.exec python hello.py` fails because the file only exists in
            the staging area. Approval exists to protect YOUR work, and a file
            you have never seen contains none of it.

            True -- everything is staged, including new files. Safer on paper,
            but the agent cannot run what it just wrote without you approving
            first. An unattended agent asks for this per write (`force_stage`).

        backup_dir:
            Where a file is copied before approval replaces it. None keeps it
            beside the staging area; the service passes its one backup tree.
        """
        self.stage_new_files = stage_new_files
        self._backup_dir = Path(backup_dir) if backup_dir else None
        self._thread_lock = threading.RLock()
        self._init_paths(workspace_dir, keep_backups)

    def _init_paths(self, workspace_dir, keep_backups: int = 5):
        self.root = Path(workspace_dir).resolve()
        self.meta_dir = self.root / STAGE_DIRNAME
        self.staged_dir = self.meta_dir / "staged"
        self.backup_dir = self._backup_dir or self.meta_dir / "backups"
        self.index_path = self.meta_dir / "staged.json"
        self.keep_backups = keep_backups
        self._index = {}
        self._sig = None
        self.root.mkdir(parents=True, exist_ok=True)
        self._load()

    # ── paths ─────────────────────────────────────────────────────────────
    def _resolve(self, rel_path: str) -> Path:
        """Resolve inside the workspace, refusing escapes.

        Same containment rule IAC enforces -- staging must not become a way
        around the boundary.
        """
        target = (self.root / rel_path).resolve()
        if target != self.root and self.root not in target.parents:
            raise ValueError(f"'{rel_path}' resolves outside the workspace")
        if self.meta_dir == target or self.meta_dir in target.parents:
            raise ValueError("refusing to stage inside the staging area")
        return target

    def _rel(self, path) -> str:
        return str(Path(path).resolve().relative_to(self.root)).replace("\\", "/")

    def _staged_path(self, rel: str) -> Path:
        return self.staged_dir / rel

    # ── index ─────────────────────────────────────────────────────────────
    def _signature(self):
        try:
            st = self.index_path.stat()
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def _load(self):
        # Signature first: a write landing while we read makes the next call
        # reload, never leaves us believing the older text is current.
        self._sig = self._signature()
        try:
            self._index = json.loads(self.index_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            self._index = {}

    def _sync(self):
        """Pick up another process's changes: a stat, and a read only if the
        index moved."""
        if self._signature() != self._sig:
            self._load()

    def _save(self):
        self.meta_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.index_path.with_name(
            "staged.%d.%d.tmp" % (os.getpid(), threading.get_ident()))
        tmp.write_text(json.dumps(self._index, indent=2), encoding="utf-8")
        # Windows refuses a replace while another process is mid-read.
        for attempt in range(20):
            try:
                os.replace(tmp, self.index_path)
                break
            except PermissionError:
                if attempt == 19:
                    raise
                time.sleep(0.02)
        self._sig = self._signature()

    @contextmanager
    def _write_lock(self):
        """Every change to the index: lock, re-read what others did, change,
        and the caller saves before the lock is let go."""
        with self._thread_lock:
            with file_lock(self.meta_dir / "staged.json.lock"):
                self._load()
                yield

    # ── live file state ───────────────────────────────────────────────────
    def _live_hash(self, target: Path):
        """Hash of the real file, or None if it does not exist."""
        try:
            return _sha(target.read_bytes())
        except OSError:
            return None

    # ── staging ───────────────────────────────────────────────────────────
    def stage_write(self, rel_path: str, content, author: str = "aether",
                    meta=None, force_stage: bool = False) -> dict:
        """Stage new content for a path. Does not touch the real file.

        meta: who and why (agent, run, driver, goal), kept with the entry so
        the approval list shows more than a diff. force_stage: stage even a
        new file, whatever `stage_new_files` says.
        """
        target = self._resolve(rel_path)
        rel = self._rel(target)

        if isinstance(content, bytes):
            data = content
        else:
            data = str(content).encode("utf-8")

        with self._write_lock():
            existing = self._index.get(rel)
            live = self._live_hash(target)

            # A brand-new file has no prior version to protect. Writing it through
            # keeps the agent functional -- it can create a script and then run it
            # in the same turn -- while every modification to something that
            # already exists still goes through review.
            if (live is None and not self.stage_new_files and not force_stage
                    and not existing):
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
                logger.info("New file written directly (nothing to protect): %s", rel)
                return {"path": rel, "action": "write", "applied": True,
                        "staged": False, "size": len(data), "existed": False}

            staged = self._staged_path(rel)
            staged.parent.mkdir(parents=True, exist_ok=True)
            staged.write_bytes(data)
            # Keep the ORIGINAL base hash across repeated edits to the same file.
            # Re-basing on each write would quietly adopt a concurrent human edit
            # as the baseline and defeat conflict detection.
            base = existing["base_hash"] if existing else live

            entry = {
                "action": "write",
                "base_hash": base,
                "staged_hash": _sha(data),
                "size": len(data),
                "author": author,
                "staged_at": time.time(),
                "existed": base is not None,
            }
            if meta:
                entry["meta"] = dict(meta)
            elif existing and existing.get("meta"):
                # A TWEAK: someone (the operator, in review) changed a staged
                # change before approving it. It stays the proposer's change, in
                # its run's group, and says who adjusted it -- review is a
                # conversation, not a takeover (2026-11-19).
                entry["meta"] = dict(existing["meta"], tweaked_by=author, tweaked_at=time.time())
                entry["author"] = existing.get("author", author)
            self._index[rel] = entry
            self._save()
        logger.info("Staged write: %s (%d bytes)", rel, len(data))
        return {"path": rel, **entry}

    def stage_delete(self, rel_path: str, author: str = "aether", meta=None) -> dict:
        """Stage a deletion. The file stays until approved."""
        target = self._resolve(rel_path)
        rel = self._rel(target)
        with self._write_lock():
            existing = self._index.get(rel)
            live = self._live_hash(target)
            if live is None:
                raise FileNotFoundError(f"'{rel}' does not exist")
            # Same rule as a write: the base is what the file was when work on
            # it began, not what it is after an earlier staged edit.
            base = existing["base_hash"] if existing else live

            staged = self._staged_path(rel)
            if staged.exists():
                staged.unlink()

            entry = {
                "action": "delete",
                "base_hash": base,
                "staged_hash": None,
                "size": 0,
                "author": author,
                "staged_at": time.time(),
                "existed": True,
            }
            if meta:
                entry["meta"] = dict(meta)
            self._index[rel] = entry
            self._save()
        logger.info("Staged delete: %s", rel)
        return {"path": rel, **entry}

    def annotate_run(self, run_id: str, **fields) -> int:
        """Add to the provenance of every staged change that run made (its
        summary and end state, once it has them). Returns how many."""
        n = 0
        with self._write_lock():
            for entry in self._index.values():
                m = entry.get("meta")
                if m and m.get("run") == run_id:
                    m.update({k: v for k, v in fields.items() if v is not None})
                    n += 1
            if n:
                self._save()
        return n

    # ── inspection ────────────────────────────────────────────────────────
    def read_effective(self, rel_path: str):
        """What Aether should see: staged content if any, else the real file.

        Without this an agent reads its own half-finished work as though it
        were on disk, or worse, re-reads the original and undoes itself.
        """
        self._sync()
        target = self._resolve(rel_path)
        rel = self._rel(target)
        entry = self._index.get(rel)
        if entry:
            if entry["action"] == "delete":
                return None
            try:
                return self._staged_path(rel).read_text(encoding="utf-8", errors="replace")
            except OSError:
                pass
        try:
            return target.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None

    def status(self, rel: str) -> str:
        """'clean' | 'pending' | 'conflict' for one staged path."""
        self._sync()
        entry = self._index.get(rel)
        if not entry:
            return "clean"
        live = self._live_hash(self._resolve(rel))
        return "conflict" if live != entry["base_hash"] else "pending"

    def pending(self) -> list:
        """Every staged change, newest first, with conflict state resolved."""
        self._sync()
        out = []
        for rel, entry in list(self._index.items()):
            try:
                target = self._resolve(rel)
            except ValueError:
                continue
            live = self._live_hash(target)
            out.append({
                "path": rel,
                "action": entry["action"],
                "author": entry.get("author", "aether"),
                "staged_at": entry.get("staged_at", 0),
                "size": entry.get("size", 0),
                "is_new": not entry.get("existed", False),
                "conflict": live != entry.get("base_hash"),
                "meta": entry.get("meta") or {},
            })
        return sorted(out, key=lambda e: e["staged_at"], reverse=True)

    def diff(self, rel_path: str, context: int = 3) -> dict:
        """Unified diff between the real file and the staged version."""
        self._sync()
        target = self._resolve(rel_path)
        rel = self._rel(target)
        entry = self._index.get(rel)
        if not entry:
            return {"path": rel, "diff": "", "action": None}

        try:
            before = target.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
        except OSError:
            before = []

        if entry["action"] == "delete":
            after = []
        else:
            try:
                after = self._staged_path(rel).read_text(
                    encoding="utf-8", errors="replace").splitlines(keepends=True)
            except OSError:
                after = []

        diff = "".join(difflib.unified_diff(
            before, after,
            fromfile=f"a/{rel}" if before else NEW_FILE,
            tofile=f"b/{rel}" if after else "<deleted>",
            n=context,
        ))
        added = sum(1 for l in diff.splitlines() if l.startswith("+") and not l.startswith("+++"))
        removed = sum(1 for l in diff.splitlines() if l.startswith("-") and not l.startswith("---"))
        return {
            "path": rel,
            "action": entry["action"],
            "diff": diff,
            "added": added,
            "removed": removed,
            "conflict": self.status(rel) == "conflict",
            "is_new": not entry.get("existed", False),
            "meta": entry.get("meta") or {},
        }

    # ── promotion ─────────────────────────────────────────────────────────
    def approve(self, rel_path: str, force: bool = False) -> dict:
        """Promote a staged change to the real file, atomically."""
        target = self._resolve(rel_path)
        rel = self._rel(target)
        with self._write_lock():
            entry = self._index.get(rel)
            if not entry:
                raise KeyError(f"nothing staged for '{rel}'")

            live = self._live_hash(target)
            if live != entry["base_hash"] and not force:
                raise Conflict(
                    f"'{rel}' changed on disk after Aether based its edit on it. "
                    f"Review the diff and re-stage, or approve with force=true to "
                    f"overwrite your version."
                )

            backup = self._backup(target, rel) if live is not None else None

            if entry["action"] == "delete":
                try:
                    target.unlink()
                except OSError as e:
                    raise OSError(f"could not delete '{rel}': {e}")
            else:
                staged = self._staged_path(rel)
                data = staged.read_bytes()
                target.parent.mkdir(parents=True, exist_ok=True)
                # Write to a temp file in the same directory, then replace, so the
                # real file is never observed half-written by your editor.
                fd, tmp = tempfile.mkstemp(dir=str(target.parent))
                try:
                    with os.fdopen(fd, "wb") as f:
                        f.write(data)
                    os.replace(tmp, target)
                except Exception:
                    if os.path.exists(tmp):
                        os.remove(tmp)
                    raise
                staged.unlink(missing_ok=True)

            del self._index[rel]
            self._save()
        logger.info("Approved %s: %s", entry["action"], rel)
        return {"path": rel, "action": entry["action"], "approved": True,
                "backup": backup, "meta": entry.get("meta") or {}}

    def reject(self, rel_path: str) -> dict:
        """Discard a staged change. The real file was never touched."""
        target = self._resolve(rel_path)
        rel = self._rel(target)
        with self._write_lock():
            if rel not in self._index:
                raise KeyError(f"nothing staged for '{rel}'")
            self._staged_path(rel).unlink(missing_ok=True)
            entry = self._index.pop(rel)
            self._save()
        logger.info("Rejected %s: %s", entry["action"], rel)
        return {"path": rel, "action": entry["action"], "rejected": True,
                "meta": entry.get("meta") or {}}

    def approve_all(self, force: bool = False) -> dict:
        """Approve everything that is not conflicted."""
        results = {"approved": [], "skipped": []}
        for item in list(self.pending()):
            rel = item["path"]
            try:
                self.approve(rel, force=force)
                results["approved"].append(rel)
            except Conflict as e:
                results["skipped"].append({"path": rel, "reason": str(e)})
            except Exception as e:
                results["skipped"].append({"path": rel, "reason": str(e)})
        return results

    def reject_all(self) -> dict:
        rels = [i["path"] for i in self.pending()]
        for rel in rels:
            try:
                self.reject(rel)
            except Exception:
                pass
        return {"rejected": rels}

    def summary(self) -> str:
        """One-line spoken/logged summary of what is waiting."""
        items = self.pending()
        if not items:
            return "No pending changes."
        conflicts = sum(1 for i in items if i["conflict"])
        new = sum(1 for i in items if i["is_new"])
        parts = [f"{len(items)} pending change{'s' if len(items) != 1 else ''}"]
        if new:
            parts.append(f"{new} new file{'s' if new != 1 else ''}")
        if conflicts:
            parts.append(f"{conflicts} with conflicts")
        return ", ".join(parts) + "."

    # ── backups ───────────────────────────────────────────────────────────
    def _backup(self, target: Path, rel: str):
        """Snapshot the user's version before it is replaced. Returns where."""
        dest = self.backup_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        kept = f"{dest}.{stamp}"
        try:
            shutil.copy2(target, kept)
        except OSError as e:
            logger.warning("Could not back up %s: %s", rel, e)
            return None
        # Trim old snapshots
        snaps = sorted(dest.parent.glob(dest.name + ".*"))
        for old in snaps[:-self.keep_backups]:
            try:
                old.unlink()
            except OSError:
                pass
        return kept
