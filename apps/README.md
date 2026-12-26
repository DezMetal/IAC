# IAC Launcher

**Find, inspect, run and stop Cell Apps.**

A **Cell App** is a program that gets its intelligence from a
[Cell](https://lab.dnet.live), speaks IAC, and declares what it is in a
`cellapp.json` rather than being configured into working. The launcher is what
holds them.

It lives inside IAC rather than in a component of its own, and that was a
deliberate decision not to name something: IAC already has an operation
registry, a runner and pipelines, so running a declared program is the same job
at a larger grain. A separate launcher would have been a third surface over one
idea. See [DESIGN.md](DESIGN.md) §1.

Apache-2.0, as part of IAC — so anyone can launch and manage the apps they
build. The apps themselves need not be open.

---

## Use it

```bash
python3 -m IAC.apps                      # what is installed, and what is up
python3 -m IAC.apps check transposer     # can it run here, and what is missing
python3 -m IAC.apps run cell serve
python3 -m IAC.apps run transposer text "Notwithstanding the aforementioned caveats..."
python3 -m IAC.apps status
python3 -m IAC.apps stop cell
```

Carry one to another machine:

```bash
python3 -m IAC.apps export transposer
python3 -m IAC.apps inspect ./transposer-0.1.cellapp
python3 -m IAC.apps import ./transposer-0.1.cellapp
```

Everything above is the `apps.*` IAC domain with argument parsing in front, so
a person and an agent do the same thing through the same code.

## `apps.*`

| Operation | Does |
|---|---|
| `apps.list` | Every Cell App found, `deep` to check each against this host |
| `apps.info` | One app's manifest in full |
| `apps.check` | Whether it can run here, and what is missing, by name |
| `apps.run` | Start a command. Refuses when the host is missing something, `force` to override |
| `apps.stop` | Stop a command, or everything an app is running |
| `apps.status` | What is running, and what exited — with its last output |
| `apps.export` | Write a portable `.cellapp` |
| `apps.inspect` | What is in a bundle, without unpacking it |
| `apps.import` | Unpack a bundle so this machine can run it |
| `apps.domains` | Register installed apps' own IAC domains, so an agent can use them directly |

For a public provider: `allow=["list", "info", "check", "status", "inspect"]`.
The rest start processes and write files.

## A manifest

```jsonc
{
  "cellapp": "1.0",
  "name": "transposer",
  "title": "Transposer",
  "summary": "Speech in, transformed speech out.",
  "version": "0.1",

  "domain": "transpose",
  "register": "Transposer.iac_domain:register",

  "commands": {
    "serve":  {"run": "Transposer.service:main", "service": true, "port": 8771},
    "text":   {"run": "Transposer.app:main", "args": ["text"]},
    "stream": {"run": "Transposer.app:main", "args": ["stream"]}
  },

  "requires": {
    "cell": true,
    "python": ">=3.9",
    "packages": ["openai-whisper", "piper-tts"],
    "capabilities": ["audio-in", "audio-out"]
  },

  "config": "config.json",
  "compute": {"mode": "local"}
}
```

A directory with that file is a Cell App. Nothing in it is launcher-specific —
it describes the app, and the launcher reads it. Unknown keys are carried and
reported, never dropped: the manifest is the author's statement of intent, and
the launcher's job is to say which parts it acted on.

## What it will not do

- **Install anything.** `apps.check` reports a missing package with the exact
  command. A launcher that silently pip-installs is how a machine becomes
  unexplainable.
- **Carry configs or models in a bundle.** A config names hosts, ports and
  keys that are wrong — or secret — elsewhere; a model is hundreds of
  megabytes the receiver may already have. Config files are excluded **by
  name**, not only when the manifest declares one, because the undeclared case
  is the dangerous one.
- **Pretend an app is running.** A process that exited is reported as exited,
  with its exit code and last output. A launcher listing three running apps,
  none of which are, is worse than no launcher.
- **Trust a bundle.** A tar entry may be named `../../anything`, be absolute,
  or be a symlink out of the tree. All three are refused, and the count is
  reported.

## Why subprocesses

An app that crashes does not take the launcher with it; two apps wanting
different versions of something is their problem rather than an import-order
puzzle; and stopping actually stops — a thread holding a model cannot be
reliably killed, a process can.

The exception is `apps.*` itself, which registers in-process: an agent calling
`apps.list` wants an answer, not a subprocess.

## Tests

```bash
python3 IAC/apps/tests/test_apps.py
```

50 checks, on temporary trees — the suite neither needs nor touches the apps
installed on this machine. It covers manifest validation, discovery, duplicate
names, bundle contents, **bundle path-escape refusal**, a command that exits
immediately not being reported as started, and that printing an app's title
cannot crash on a Windows console.

## State

| Piece | |
|---|---|
| `manifest.py` | Reading, validating, describing a `cellapp.json` | ✅ |
| `registry.py` | Discovery and host readiness | ✅ |
| `runner.py` | Run, stop, status, output capture | ✅ |
| `bundle.py` | `.cellapp` export and import | ✅ |
| `console.py` | Printing that cannot fail the thing it describes | ✅ |
| `../apps_ops.py` | `apps.*` | ✅ |
| `__main__.py` | The CLI | ✅ |
| A UI | Not built. `IAC/web/` and Aether's dashboard are the candidates — see DESIGN.md §8 | ❌ |
| Pipelines as apps | Not built. A pipeline is a command with no code of its own | ❌ |
| Remote run | Not built. `Cell.deploy` is the shape for that | ❌ |

---

## Where a service listens

A service's network is two keys in the config its manifest declares, and a
sibling `config.local.json` (this machine's settings, kept out of git)
overrides them:

```jsonc
{"host": "127.0.0.1", "port": 8757}   // this machine only -- the safe default
{"host": "0.0.0.0",   "port": 8757}   // every interface: LAN and Tailscale too
```

An app with a second service on a port of its own keeps that one under
`"<command>_port"` (Kiosk's `tools` command: `"tools_port": 8767`); `port` is
always the first service's. A command's optional `"title"` is its name for a
person, so two buttons never read the same.

That is the whole convention, so any tool can read and change an app's
network without knowing the app: write `host`/`port` into its
`config.local.json`, restart the command. Keep loopback the default, and
give anything that can act on the machine a key or PIN before it listens on
`0.0.0.0`.

---

## Tools and data a Dash can show

A Cell App may list the tools and data sources it offers, so a Dash can draw
tiles and rows without being edited for each app. Both blocks are optional and
each names a command that is a service.

```jsonc
"tools": {"command": "serve", "status": "/api/tools/status",
          "list": [{"id": "labels", "title": "Label maker",
                    "page": "/tools/labels", "blurb": "Print shelf labels."}]},
"data":  {"command": "serve", "status": "/api/data/status",
          "sync": "/api/data/sync", "drop": "/api/data/drop",
          "publish": "/api/data/publish"}
```

Each `tools.list` entry needs an `id` (lowercase, unique, up to 41
characters), a `title` and a `page` starting with `/`; `blurb` is optional.
`tools.status` is optional: a GET that returns
`{id: {applies, badge, ok, next, detail}}`, with `record` optional.
`data.status` is required; `sync`, `drop` and `publish` (send the app's output to where it is shown, e.g. a kiosk's online copies) are optional. Every path starts
with `/`. `Manifest.tool_urls()` gives each tool's absolute URL when the
command declares a port, and `None` otherwise. Mistakes appear in
`problems()`.

---

## Data that belongs to the machine

An app that keeps records on the computer it runs on (exports people kept, decisions they made) lists
those folders as `"local": ["data", "cache"]` in its manifest. A bundle carries them for a first
install; an update (`apps.import` with overwrite) never overwrites a file already there, and only adds
new ones, so updating an app can never replace what people made on that machine. The import reports
`kept_local`. Added 2026-11-30, after a Kiosk update on a store's laptop would have done exactly that.

## Offering operations to an MCP client (draft)

An app with a `domain` and `register` can offer some of its operations to an MCP client through IAC's
one bridge (`IAC/mcp_bridge.py`), never through a server of its own:

```json
"mcp": {"reads": ["weave.boards", "weave.board*"], "writes": []}
```

A read is served only when the operation itself declares `readonly`; a write only when it is named
outright (no patterns). Everything else is refused by name. The client sees three tools, `find`,
`describe` and `call`, however many operations are offered. `python3 -m IAC.mcp_bridge --app <name>
--show` prints what would be offered and what was refused. The standard is a draft:
`DNetLab/MCP-STANDARD.md`.

## An optional web GUI

A Cell App may declare one:

```jsonc
"ui": {"route": "/", "command": "serve", "title": "Transposer"}
```

The app serves it. The launcher only knows where to point a browser — a
launcher that rendered app interfaces becomes the thing every app has to be
written for, and its release cadence becomes every app's.

What the app writes is a markup fragment and some fetch calls. The shell, DSS,
the theme controller, the header and the footer come from `IAC/apps/ui.py`, so
every Cell App GUI is one family by construction rather than by everyone
remembering.

**No CSS in an app.** DSS is the house stylesheet and `DSS/README.md` is
explicit that its directory is the single source of truth. `ui.py` serves the
canonical `DSS/dss.css` when the lab tree is present and a synced copy
otherwise, and reports which — `IAC/apps/ui/` is registered in
`DSS/targets.json`, so `python sync.py` keeps that copy current.

**Two layouts.** `shell(..., layout="page")` (the default) is a document:
header, content, a footer that stays at the bottom of a short page. A tool
that owns the window — a canvas, an editor, a map — passes `layout="app"`:
one compact top bar with a theme toggle, then `main` filling exactly what is
left, no footer and no page scroll, so nothing is clipped at the edges or the
bottom. Its own layout stylesheet goes in `styles=[...]`, in the head after
DSS. Both put DSS's backdrop (`.dss-bg-grid`) on the body, because glass with
nothing behind it reads as a flat panel — DSS rule 00000. *Added 2026-10-24
for Weave, whose first board sat in a fixed box inside the page column and
read as cut off on every side.*

Use real DSS classes. `dss-button`, `dss-card`, `dss-field`, `dss-input`,
`dss-select`, `dss-textarea`, `dss-tag`, `dss-status`, `dss-dot`,
`dss-eyebrow`, `dss-container`, `dss-rule-iri`, `dss-bar`. There is no
`dss-btn`, `dss-callout`, `dss-muted` or `dss-check` — those were invented in
a first draft and the page rendered unstyled while looking finished in the
source. The suite checks for them.

Three rules from `DNetLab/WEB_STANDARDS.md` are enforced by the shell, because
they are about not shipping something that looks broken: it renders a
`<noscript>` rather than sitting on "loading" forever; secondary detail goes
in a `.dss-bar` or behind a keyline rather than shrunken grey type; and the
tagline is not used as decoration.

## Making one

```bash
python3 -m IAC.apps new note-taker --kind ui --needs-cell \
    --summary "Keeps short notes and finds them again."
```

or `apps.new` over IAC. `kind` is `service`, `ui` or `tool`. It writes a
manifest, an IAC domain, a CLI, a service, a GUI and a config — **all running
before you change anything**, because a shape is easier to learn from a file
that runs than from documentation about one that would.

`SKILL.md` beside this file is the authoring guide for an agent: what to
replace, the rules that are not style, and the DSS vocabulary. It carries
skill frontmatter so Aether or any agent host can load it directly.

It will not overwrite an existing directory, invent requirements the app did
not ask for, or write a plausible-sounding summary for an app that does
nothing yet.
