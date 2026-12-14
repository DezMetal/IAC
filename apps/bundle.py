# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: Copyright (c) 2026 D-Net Lab <https://lab.dnet.live>
#
# Part of IAC (Integrated Agent Core), created and maintained by D-Net Lab.
# Attribution is required on redistribution; the D-Net Lab name is not
# licensed by Apache-2.0 (see TRADEMARKS.md).
"""
`.cellapp` bundles -- a Cell App you can carry.

A bundle is a gzipped tar of one app's directory: its manifest, its code, and
nothing else. Export on one machine, import on another, run `setup`.

WHAT A BUNDLE DELIBERATELY DOES NOT CARRY

* **Configs.** A config names hosts, ports, paths and keys, every one of which
  is wrong on another machine -- and some of which are secrets. Carrying one
  is how a credential ends up in a file someone emails around.
* **Models.** Hundreds of megabytes the receiving host may already have, and
  which Cell is responsible for anyway.
* **Caches, logs, recordings.** Not part of the app, and in the case of
  recordings, actively none of the recipient's business.

So an import gives you a runnable app that still needs configuring, and says
so. That is the honest division: a bundle is the program, not the deployment.

IMPORT IS NOT INSTALL

`import_bundle` unpacks and validates. It does not install dependencies,
because `apps.check` can report them with the exact command and a launcher that
silently pip-installs is how a machine becomes unexplainable. See DESIGN.md §4.

Bundles are untrusted input, so paths are checked before extraction -- a tar
entry may name `../../etc/anything` and Python will happily write it.
"""

import io
import json
import os
import shutil
import tarfile
import time

from .manifest import MANIFEST_NAME, Manifest, load, terms_version

__all__ = ["export_app", "import_bundle", "inspect_bundle", "SUFFIX",
           "TermsRequired", "TERMS_RECORD"]

#: Where an install keeps who accepted an app's own terms, and which version.
#: It belongs to the machine, so a bundle never carries it.
TERMS_RECORD = "TERMS_ACCEPTED.json"


class TermsRequired(ValueError):
    """The bundle declares its own terms and nobody has accepted this version
    here yet. `terms` holds {"app", "file", "version", "text"} to show."""

    def __init__(self, message, terms):
        ValueError.__init__(self, message)
        self.terms = terms

SUFFIX = ".cellapp"

#: Never travels. Configs and models are excluded for the reasons above;
#: the rest is noise.
_EXCLUDE_DIRS = {
    "__pycache__", ".git", ".pytest_cache", "node_modules", "venv", ".venv",
    "site-packages", "dist", "build", "models", "logs", "recordings",
    # The exporting machine's own working state, never the app's: a
    # `.dnetlab` card is the lab's notes about the folder, and editor and
    # agent settings are one person's (2026-12-02: a store's Kiosk bundle
    # carried the lab's card and log about that store).
    ".dnetlab", ".claude", ".vscode", ".idea",
}
#: Folders at the top of an app that hold the exporting machine's working state:
#: a `cache/` is rebuilt where the app runs. Carried, it told a store's new computer
#: that it had already synced from Cova, with the lab's stale copy (2026-12-07).
_EXCLUDE_ROOT_DIRS = {"cache"}
_EXCLUDE_SUFFIXES = (".pyc", ".pyo", ".log", ".wav", ".mp3", ".bak", ".tmp",
                     ".onnx", ".gguf", ".pt", ".bin", ".safetensors")
_EXCLUDE_NAMES = {"config.local.json", "config.json.bak", ".env",
                  ".env.local", "secrets.json", "credentials.json",
                  "TERMS_ACCEPTED.json"}

#: Config files, excluded by NAME rather than only by what the manifest
#: declares. The first version keyed solely off `manifest.config`, so an app
#: whose manifest did not name its config shipped it anyway -- and a config is
#: exactly the file that holds an api key. A rule that only protects the
#: declared case does not protect the dangerous one.
_CONFIG_NAMES = {"config.json", "config.local.json", "config.yaml",
                 "config.yml", "config.toml", "settings.json"}


def _excluded(name):
    if name in _EXCLUDE_NAMES or name in _EXCLUDE_DIRS:
        return True
    return name.endswith(_EXCLUDE_SUFFIXES)


def export_app(manifest, out_path=None, include_config=False, include_local=True):
    """Write a `.cellapp` for this app. Returns the path.

    `include_config` exists for moving an app between two of your own machines
    and defaults off. It is reported in the bundle's metadata, so an importer
    can see that one came with a config rather than discovering it.

    `include_local=False` leaves out the folders the manifest calls `local`
    (this machine's own data). A program delivered to a client is the program
    only: the client's data is theirs, starts clean on a fresh install and is
    fetched there, and the maker's own working data never ships (operator,
    2026-12-09). Moving an app between your own machines keeps the default.
    """
    if not manifest.root or not os.path.isdir(manifest.root):
        raise ValueError("app %r has no directory to export" % manifest.name)

    out_path = out_path or os.path.join(
        os.getcwd(), "%s-%s%s" % (manifest.name, manifest.version, SUFFIX))

    skipped = []
    # Every config name, plus whatever this manifest calls its own. Not only
    # the declared one -- see the note on `_CONFIG_NAMES`.
    configs = set(_CONFIG_NAMES)
    declared = os.path.basename(manifest.config_path or "")
    if declared:
        configs.add(declared)

    local_dirs = set() if include_local else {str(d).strip("/\\") for d in (manifest.local or [])}

    def filter_entry(info):
        parts = info.name.split("/")
        base = parts[-1]
        if len(parts) > 1 and parts[1] in _EXCLUDE_ROOT_DIRS:
            skipped.append(info.name)
            return None
        if len(parts) > 1 and parts[1] in local_dirs:
            skipped.append(info.name + " (this machine's data, not carried)")
            return None
        for part in parts[1:]:
            if _excluded(part):
                skipped.append(info.name)
                return None
        if base in configs and not include_config:
            skipped.append(info.name + " (config, not carried)")
            return None
        # Ownership and permissions are the exporting machine's, not the
        # importing one's.
        info.uid = info.gid = 0
        info.uname = info.gname = ""
        return info

    root_name = manifest.name
    with tarfile.open(out_path, "w:gz") as tar:
        tar.add(manifest.root, arcname=root_name, filter=filter_entry)
        meta = {
            "bundle": "1.0",
            "app": manifest.name,
            "version": manifest.version,
            "title": manifest.title,
            "exported_at": time.time(),
            "includes_config": bool(include_config),
            "includes_local": bool(include_local),
            "requires": manifest.requires,
            "note": ("Configs and models are not carried. Run the app's setup "
                     "after importing." if not include_config else
                     "This bundle carries a config from the exporting "
                     "machine; check its hosts and keys."),
        }
        blob = json.dumps(meta, indent=2).encode("utf-8")
        info = tarfile.TarInfo("%s/.bundle.json" % root_name)
        info.size = len(blob)
        info.mtime = int(time.time())
        tar.addfile(info, io.BytesIO(blob))

    return {"path": out_path,
            "bytes": os.path.getsize(out_path),
            "skipped": len(skipped),
            "includes_config": bool(include_config)}


def _safe_members(tar, destination):
    """Yield members that stay inside `destination`.

    A bundle is untrusted input. A tar entry may be named `../../.bashrc` or
    be an absolute path or a symlink pointing out of the tree, and Python will
    extract all three without complaint.
    """
    destination = os.path.abspath(destination)
    for member in tar.getmembers():
        if member.name.startswith(("/", "\\")) or ".." in member.name.split("/"):
            continue
        if member.issym() or member.islnk():
            # A link in an app bundle has no legitimate use and is the
            # easiest way to escape the destination.
            continue
        target = os.path.abspath(os.path.join(destination, member.name))
        if not target.startswith(destination + os.sep) and target != destination:
            continue
        yield member


def inspect_bundle(path):
    """What is in a bundle, without unpacking it."""
    if not os.path.isfile(path):
        raise ValueError("no bundle at %s" % path)
    try:
        with tarfile.open(path, "r:gz") as tar:
            names = [m.name for m in tar.getmembers()]
            meta, manifest_data = None, None
            for member in tar.getmembers():
                base = os.path.basename(member.name)
                if base == ".bundle.json" and meta is None:
                    meta = json.loads(
                        tar.extractfile(member).read().decode("utf-8"))
                elif base == MANIFEST_NAME and manifest_data is None:
                    manifest_data = json.loads(
                        tar.extractfile(member).read().decode("utf-8"))
    except tarfile.TarError as exc:
        raise ValueError("%s is not a readable bundle: %s"
                         % (os.path.basename(path), exc))

    if manifest_data is None:
        raise ValueError("%s contains no %s, so it is not a Cell App bundle"
                         % (os.path.basename(path), MANIFEST_NAME))

    manifest = Manifest(manifest_data)
    return {"meta": meta, "manifest": manifest.to_dict(),
            "files": len(names), "bytes": os.path.getsize(path),
            "problems": manifest.problems(),
            "terms": _bundle_terms(path, manifest)}


def _bundle_terms(path, manifest):
    """The app's own terms as the bundle carries them, or None."""
    declared = manifest.terms
    if not declared:
        return None
    member = "%s/%s" % (manifest.name, declared["file"])
    try:
        with tarfile.open(path, "r:gz") as tar:
            text = tar.extractfile(member).read().decode("utf-8")
    except (KeyError, AttributeError, tarfile.TarError):
        raise ValueError("%s declares terms in %s, but the bundle does not carry "
                         "that file" % (os.path.basename(path), declared["file"]))
    version = terms_version(text)
    if not version:
        raise ValueError("%s's terms (%s) have no \"Version X\" line"
                         % (os.path.basename(path), declared["file"]))
    return {"app": manifest.name, "file": declared["file"], "version": version,
            "text": text}


def _installed_local(target):
    """The `local` folders the installed copy's manifest declares, before an update."""
    try:
        with open(os.path.join(target, MANIFEST_NAME), encoding="utf-8") as handle:
            return [str(p) for p in json.load(handle).get("local") or []]
    except (OSError, ValueError, AttributeError):
        return []


def _machine_owned(rel_parts, local_dirs):
    """True for a file an export never carries: this machine's own state, which
    an update must leave where it is (data, configs, caches, logs, records)."""
    if rel_parts[0] in _EXCLUDE_ROOT_DIRS or rel_parts[0] in local_dirs:
        return True
    if any(_excluded(part) for part in rel_parts):
        return True
    base = rel_parts[-1]
    # A config's copies are this machine's too (the store's config.local.json.before-live).
    return (base in _CONFIG_NAMES or base == TERMS_RECORD
            or any(base.startswith(c + ".") for c in _CONFIG_NAMES))


def _set_aside_dropped(target, destination, name, shipped, local_dirs):
    """After an update, move the app's code files the new bundle no longer carries
    out of the app, into `<destination>/.replaced/<name>-<time>/`.

    Laying a bundle over the old folder left them in place, and a left-over file can
    still be the one that runs. Measured 2026-12-14: after the Kiosk's grass edition
    stopped carrying its own screens (they moved to the shared dispensary layer),
    every store install updated in place kept release 16's services/grass/web/app.js,
    which wins over the shared one, so releases 18-20's screen fixes never reached a
    tablet. What an export never carries (this machine's data, configs, caches, logs,
    terms records) is never touched; what is moved is kept, not deleted, and counted.
    """
    local_dirs = {str(d).strip("/\\").replace("\\", "/") for d in local_dirs}
    stamp = time.strftime("%Y%m%d-%H%M%S")
    aside = os.path.join(destination, ".replaced", "%s-%s" % (name, stamp))
    count = 0
    for dirpath, dirnames, files in os.walk(target):
        rel_dir = os.path.relpath(dirpath, target).replace("\\", "/")
        parts_dir = [] if rel_dir == "." else rel_dir.split("/")
        if parts_dir and _machine_owned(parts_dir + ["-"], local_dirs):
            dirnames[:] = []                             # a folder of this machine's own state
            continue
        for fname in files:
            parts = parts_dir + [fname]
            if _machine_owned(parts, local_dirs):
                continue
            if "%s/%s" % (name, "/".join(parts)) in shipped:
                continue
            dest = os.path.join(aside, *parts)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.move(os.path.join(dirpath, fname), dest)
            count += 1
    return {"count": count, "to": aside if count else None}


def _terms_accepted(target, version):
    try:
        with open(os.path.join(target, TERMS_RECORD), encoding="utf-8") as handle:
            return json.load(handle).get("version") == version
    except (OSError, ValueError):
        return False


def import_bundle(path, destination, overwrite=False, accepted=None):
    """Unpack a bundle into `destination`. Returns what landed.

    Validates the manifest before writing anything: a bundle that is not a
    Cell App should not leave a half-extracted directory behind.

    An app that declares its own terms (`terms` in its manifest) is installed
    only once a person has accepted that version of them: `accepted` is
    {"name", "role"} (and optionally "how"), recorded in the app's folder as
    TERMS_ACCEPTED.json. An update with the same version needs nothing; a new
    version raises TermsRequired until it is accepted.
    """
    info = inspect_bundle(path)
    name = info["manifest"]["name"]
    if not name:
        raise ValueError("the bundle's manifest has no 'name'")

    target = os.path.join(os.path.abspath(destination), name)
    if os.path.exists(target) and not overwrite:
        raise ValueError("%s already exists. Pass overwrite to replace it -- "
                         "and note that its config would survive, since "
                         "bundles do not carry one." % target)

    terms = info.get("terms")
    record = None
    if terms and not _terms_accepted(target, terms["version"]):
        who = accepted or {}
        if not accepted:
            raise TermsRequired(
                "%s comes with its own terms (version %s, %s). They must be read "
                "and accepted, by a named person and their role, before it is "
                "installed." % (name, terms["version"], terms["file"]), terms)
        if not str(who.get("name") or "").strip() or not str(who.get("role") or "").strip():
            raise TermsRequired("accepting %s's terms needs the name and role of the "
                                "person accepting them" % name, terms)
        record = {"app": name, "version": terms["version"], "file": terms["file"],
                  "accepted_at": time.strftime("%Y-%m-%d %H:%M"),
                  "name": str(who["name"]).strip(), "role": str(who["role"]).strip(),
                  "by": os.environ.get("USERNAME") or os.environ.get("USER") or "?",
                  "computer": os.environ.get("COMPUTERNAME") or os.environ.get("HOSTNAME") or "?",
                  "how": who.get("how") or "accepted on import"}

    os.makedirs(destination, exist_ok=True)
    updating = os.path.isdir(target)
    old_local = _installed_local(target) if updating else []
    # The app's own data on this machine (the manifest's `local` folders) is
    # never overwritten by an update: a file already there stays as it is; a
    # new one is added. Without this, updating an app replaced the records
    # people had made on this machine with the exporting machine's copy.
    local = [name + "/" + p.replace("\\", "/") + "/" for p in info["manifest"].get("local") or []]
    kept = 0
    with tarfile.open(path, "r:gz") as tar:
        members = list(_safe_members(tar, destination))
        refused = len(tar.getmembers()) - len(members)
        # The bundle's top-level directory is the app name, so extracting
        # into `destination` produces `destination/<name>`.
        for member in members:
            if any(member.name.startswith(p) for p in local) and                     os.path.lexists(os.path.join(destination, *member.name.split("/"))):
                kept += 1
                continue
            tar.extract(member, destination)
    replaced = (_set_aside_dropped(target, destination, name, {m.name for m in members},
                                   set(old_local) | set(info["manifest"].get("local") or []))
                if updating else {"count": 0, "to": None})

    manifest_path = os.path.join(target, MANIFEST_NAME)
    if not os.path.isfile(manifest_path):
        raise ValueError("the bundle unpacked but there is no %s at %s"
                         % (MANIFEST_NAME, target))
    manifest = load(manifest_path)
    if record:
        with open(os.path.join(target, TERMS_RECORD), "w", encoding="utf-8") as handle:
            json.dump(record, handle, indent=2)

    return {"app": manifest.name, "path": target,
            "terms": ({"version": terms["version"], "accepted": bool(record) or "earlier"}
                      if terms else None),
            "version": manifest.version,
            "refused_members": refused, "kept_local": kept,
            "set_aside": replaced["count"], "set_aside_to": replaced["to"],
            "problems": manifest.problems(),
            "includes_config": bool((info.get("meta") or {}).get("includes_config")),
            # Say what really came: a bundle exported with --include-config
            # carried its shared settings, and "nothing is configured" was
            # then wrong (2026-12-02, the first store install).
            "next": (("Its shared settings came with it; this machine's own "
                      "(config.local.json: PINs, sign-ins, ports) never travel. "
                      if (info.get("meta") or {}).get("includes_config") else
                      "Nothing is configured yet: this bundle carries no config "
                      "or models. ")
                     + "Run `apps.check %s` to see what this host is missing."
                     % manifest.name)}
