![Your TM1 model, grown small: a bonsai grows out of a miniature server rack, pruning shears beside it](docs/images/header.jpg)

# tm1-bonsai

[![tests](https://github.com/flameY3T1/tm1-bonsai/actions/workflows/tests.yml/badge.svg)](https://github.com/flameY3T1/tm1-bonsai/actions/workflows/tests.yml)
![Status: alpha](https://img.shields.io/badge/status-alpha-orange)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)
![TM1 v11](https://img.shields.io/badge/TM1-v11-2d7d4f)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

Turn a copy of your TM1 production model (Planning Analytics v11) into a small,
anonymized development model. No TM1 server needed: it works directly on the
files of the `data` folder.

A plain copy of production is too big, full of real names, and starts with
active chores. tm1-bonsai makes a better one:

- **Shrink:** delete years, elements, cells or whole cubes.
- **Anonymize:** rename customers and staff, delete users, alter numbers.
- **Start safely:** chores off, own server name, ports and folders.
- **Repeat:** all steps are in one JSON file, run it again any time.

> **Warning: alpha, not for production use.** It writes TM1's binary files and
> can damage a model for good. Work on a copy only and check every result: a run
> does not guarantee full anonymization, see [Limits](#limits).

## Try it in a minute

Python 3.10 or newer, nothing to install, demo model included (on Windows
`python` instead of `python3`):

```bash
python3 tests/fixture.py out/demo            # writes a small demo model
python3 -m tm1files examples/demo.json       # builds the development copy in out/demo_dev
```

The log ends with `residues: 3 of 95 removed names still in files`. That is
expected: three deleted users stay as comment authors in text cells of
`SalesComment.cub`. The search shows what is left to check before you hand a copy
on; with `--strict` such a run ends with exit code 2, the copy is there all the same.

The same run file can be edited and started on a browser page, see
[Quick start](#quick-start).

![Browser page: model, steps and the result of a run](docs/screenshots/build.png)

![Comparison of source and copy: changed branches of a dimension](docs/screenshots/compare.png)

Both pictures show the synthetic test model of `tests/fixture.py`.

Contents: [Try it](#try-it-in-a-minute) · [What it does](#what-it-does) · [Setup](#setup) ·
[Quick start](#quick-start) · [Run file](#run-file) ·
[Steps in detail](#steps-in-detail) · [Browser page](#browser-page) ·
[For AI agents](#for-ai-agents) · [Your own model](#your-own-model) ·
[What is proven](#what-is-proven) · [Limits](#limits) · [License](#license)

## What it does

| Goal | Step in the run file | Effect |
|---|---|---|
| Shrink | `delete_elements` | Delete elements with all their cells in all cubes. For a consolidation only the node goes; the elements below it stay. Select by pattern (`C_AT_.*`), so a later run also catches new elements. |
| | `keep_elements` | Keep only the named elements, with everything below them and the parents above; the rest of the main hierarchy is deleted. |
| | `delete_cells` | Empty a cube or delete cells by filter (`Period: Y2024`). A consolidation stands for everything below it. |
| | `delete_cube` | Delete a whole cube with its rules, views and companion cubes, its entries in the control cubes and the dimensions no other cube uses. If rules, processes or views of other objects name the cube, only with `force`. |
| | `remove_feeders` | Remove the stored feeders of one cube or of all. The server rebuilds them at start. |
| Anonymize | `anonymize_elements` | Rename elements by pattern (`CUSTOMER_{n:04d}`), with `seed` in a shuffled order. Overwrite aliases and text attributes by pattern. |
| | `anonymize_attribute` | Replace the values of a text attribute, such as managers or suppliers (`Person {n}`). Equal values get equal replacements. |
| | `delete_clients` | Delete every user except those in `keep` (default `Admin`), with group memberships, properties and entry in the performance monitor. Text cells that hold a deleted user's name (a comment author, for example) stay; the residue search names them. Kept users stay as they are, with name, password, private views, subsets and sandboxes. The private folders of everybody else go, also those of users the server no longer knows. |
| | `rename_elements` | Rename specific elements (old = new). |
| Compare | `compare.compare(a, b)`, view "Compare versions" | Compare two states offline: files, elements, cells by element name, rules and processes line by line. Not a step of the run file, changes nothing. |
| Alter data | `randomize_cube` | Scale stored numbers by a factor. Same seed, same values. Text, sign and whole numbers stay. |
| Start safely | always | All chores of the copy are set inactive. |
| | `rewrite_paths` | Point paths in processes and cube text cells from the production server folder to the dev environment's (data sources, TI code, configuration cubes). |
| | `paths` | The same for other folders, also other drives and shares. |
| | key `cfg` | A `tm1s.cfg` of its own: server name, ports and folders must differ from production, `StartupChores` is dropped. |

When renaming and anonymizing, the tool follows every place a name appears in.
These are the `.dim`, all hierarchies, the element table of every affected cube,
rules, processes, views, attributes that point to the element, and uploaded
Excel workbooks (formulas, values, text).

Before each run the tool checks the steps against the source, before it copies
anything (`run.lint`): unknown keys, missing cubes, dimensions, attributes and
elements, filters on dimensions the cube does not have, a spread outside 0 to 1,
steps on a cube deleted earlier. Errors stop the run, warnings go to the log.

Every run ends with two checks:

- **Residue search:** Does any deleted or renamed name still appear in any file
  of the copy? The search also looks into uploaded `.xlsx` files, there only for
  renamed names: a deleted name in a workbook is not something a run can remove.
- **Path warning:** Which processes and cubes still name a production folder
  (the server folder and the folders from `paths`)? Such processes would read or
  write production files from the dev environment. With `rewrite_paths` and
  `paths` the run points them elsewhere first.

## Setup

- Python 3.10 or newer (tested with 3.10, 3.12 and 3.13 on Linux and WSL, with 3.14 on Windows).
  Standard library only, no `pip install`.
- Linux, WSL or Windows. The TM1 server itself runs on Windows; under WSL its
  folders are below `/mnt/c/…`, and reading them is slower than on Windows itself
  (50 to 75 MB/s measured).
- No build, no installation: work in the project folder and call the modules with
  `python3 -m tm1files …`. `pip install .` also works and puts the same
  modules on the path.
- On Linux and WSL, `prlimit --as=2000000000` in front of every call that reads
  model files limits memory to 2 GB. On Windows, leave it out (see
  [Windows](#windows)).
- Only for `tests/ui_check.py`: Playwright with Chromium
  (`pip install playwright && playwright install chromium`). This test starts its
  server with `prlimit` and so runs on Linux and WSL only.

Check that everything is ready:

```bash
python3 -c "import tm1files.model, tm1files.run, tm1files.gui; print('ok')"
prlimit --as=2000000000 python3 tests/roundtrip.py /path/to/model/data   # reads every .dim/.cub, changes nothing
```

### Windows

Every command in this README works the same way, with three differences:

- The interpreter is called `python` (or `py`), not `python3`.
- Leave out `prlimit --as=2000000000`. Windows has no such simple limit. The tool
  does not need one: it reads cubes in 8 MB pieces, so its memory does not grow
  with the cube size (a whole run on a 1.6 GB model peaked at 364 MB, the round
  trip at 440 MB). To keep an eye on it, watch the Python process in the Task
  Manager.
- Paths in the run file are Windows paths, with `\\` in JSON.

Output redirected to a file (`> run.log`) is written in the console's code page,
so names with umlauts come out garbled. Set `set PYTHONUTF8=1` (PowerShell:
`$env:PYTHONUTF8 = 1`) before the command.

```bat
python -c "import tm1files.model, tm1files.run, tm1files.gui; print('ok')"
python tests\roundtrip.py D:\TM1\MyModel\Data --max-mb 500
python -m tm1files.gui run.json
```

`tests/ui_check.py` is the one test that needs Linux or WSL.

How long things take: reading a model in the browser page and `summary` count
every cell, about one to two minutes per 100 million cells (a 4.4 GB model with
124 million cells took about a minute under WSL; on a Windows machine a 2.9 GB
cube with 178 million cells took 132 s). A model of 20 GB and more therefore
takes many minutes before the page shows it. The round trip reads every file
once more; `--max-mb` leaves out the largest cubes for a first quick check.

## Quick start

> **What a finished run does not remove:** kept users keep their production
> passwords and their private views, subsets and sandboxes. Processes with ODBC
> keep DSN and credentials and reach the production database when started.
> Text cells with a deleted user's name and free-text attributes that no
> `anonymize_attribute` step names stay. Exit code 0 does not mean the copy is
> fully anonymized: read the `warning:` and `residues:` lines, or use `--strict`.

```bash
# 1. A small demo model to try things on (or use the data folder of your own model)
python3 tests/fixture.py out/demo                 # writes out/demo/data and out/demo/tm1s.cfg

# 2. Create a run file (template: examples/demo.json)
cp examples/demo.json run.json                    # run.json is not in Git
#    Then edit "source", "target" and everything under "cfg" in run.json.
#    The template gives paths relative to examples/; after copying they no longer fit.

# 3. Only check, copy nothing
prlimit --as=2000000000 python3 -m tm1files run.json --check

# 4a. Browser page, then open the printed link http://127.0.0.1:8765/?key=… (under WSL also from Windows)
prlimit --as=2000000000 python3 -m tm1files.gui run.json

# 4b. or without the page, repeatable, for example nightly by cron
prlimit --as=2000000000 python3 -m tm1files run.json --replace
```

Command line:

| Call | Effect |
|---|---|
| `python3 -m tm1files run.json` | Whole run. Stops if the target exists already. |
| `… run.json --replace` | Replaces a target from an earlier run. |
| `… run.json --check` | Only the check against the source, copies nothing. With no findings: `ok: no errors, no warnings`. |
| `… --strict` | Added to a run or `--check`: exit code 2 if there was a warning or the residue search found names. |
| `python3 -m tm1files summary <data>` | Cubes (dimensions, cells, size) and dimensions as JSON. |
| `python3 -m tm1files.compare <A> <B>` | Comparison of two `data` folders as JSON. |

Exit code 0 means done, 1 means stopped (message on stderr, starting with
`error:`), 2 only occurs with `--strict`. The log goes to stdout. When a run
stops, the previous target stays unchanged. With exit code 2 the target is
complete; the lines with `warning:` and `residues:` in the log say what to
check.

Lines in the log of a run:

| Line | Meaning |
|---|---|
| `copied <source>: … MB` | Size of the copy before the steps. |
| `chores set inactive: …` | Only the chores that were active in the source. The others were inactive already. |
| `step n <step>: … files` | Number of changed files. |
| `step n <step>: … cells` | Number of deleted or changed cells. For `randomize_cube` only cells with a new value; small whole numbers often stay the same. |
| `paths: old -> new in … places of … files` | Paths pointed elsewhere. |
| `wrote …/tm1s.cfg: …` | Settings written. `=None` means: line removed. |
| `residues: x of y removed names still in files` | Residue search: `y` deleted or renamed names (elements, users, cubes), `x` of them are still in a file. The files follow below, one line per name; above 100 names first the files that hold the most, then the first 100 names. A name of one or two characters is marked, its hits are often other text. It looks for whole names: an element named after a renamed one (`TOTAL_KAM_03` after renaming `KAM_03`) keeps its name and is not counted; rename it in the same step. |
| `done: <target>, … MB` | Done, size afterwards. |

The run creates the folder above `target` itself.

On the demo model the run ends with `residues: 3 of 95 removed names still in
files`: the three deleted users stay as comment authors in text cells of
`SalesComment.cub`. That is expected (see `delete_clients` above).

Warnings in the log (`warning: …`) that do not stop the run:

- Findings of the check that are not errors (`warning: step n: …`).
- Processes or cubes that still name a folder of the source after the run.
- Processes with an ODBC data source. DSN and credentials stay as they are; started
  by hand, such a process reaches the production database.
- A forced step deletes something that a rule names: the server starts, but skips those rule statements and logs `Error loading rules … Element not found`; started as a program rather than a service, it waits in a `TM1 Error` window first. The check tells two kinds apart: a name in a rule's area (`['2020'] = N: …`, or any feeder) only calculated cells that are gone with it; a name in a formula (`DB(…, '2020', …)`), or in a set of an area that also names what stays (`[{'2025','2026'}]`), changes the cells the statement calculates. A quoted text compared as a string (`… @< '2023-12'`) does not count. The line lists rule and name.
- A run without `delete_clients`: all users stay with their names, passwords and private folders.
- Folders in the data directory that are no user's stay as they are (a namespace folder, a folder of exported files).
- `tm1s-log.properties` still names a folder of the source.

After a step with `dim_only` the log names the cubes whose files still hold the deleted cells.

From Python:

```python
from tm1files import run, model
spec = run.load('run.json')                    # paths relative to the run file
print(run.lint(spec))                          # [(step, 'error'|'warning', text)], copies nothing
run.run(spec, replace=True, log=print)         # whole run
model.delete_cells('/path/data', 'MyCube', {'Years': ['2023']})   # a single change straight on a folder
```

## Run file

```json
{
 "source": "../out/demo/data",
 "target": "../out/demo_dev/data",
 "steps": [
  {"step": "delete_elements", "dimension": "Customer", "match": "C_AT_.*"},
  {"step": "anonymize_elements", "dimension": "Customer", "match": "C_.*", "pattern": "CUSTOMER_{n:04d}"},
  {"step": "delete_clients"},
  {"step": "randomize_cube", "cube": "Sales", "seed": "demo", "spread": 0.3}
 ],
 "cfg": {"ServerName": "demo_dev", "PortNumber": 12011, "HTTPPortNumber": 8026,
         "DataBaseDirectory": "C:\\TM1\\demo_dev\\data", "LoggingDirectory": "C:\\TM1\\demo_dev\\logs"}
}
```

Paths are relative to the run file. These rules apply to the source:

- The source is never changed.
- The run replaces an existing target only with `--replace`, and only if the
  folder comes from an earlier run (marker file `.tm1-bonsai`).
- The run builds in `<target>.partial` and swaps only at the end. If a step
  fails, the last good copy stays.
- The run refuses a source that is, holds or lies inside the target,
  `<target>.partial` or `<target>.old`, because it deletes those two folders.
- With `cfg`, source and target need different parent folders, also behind links.
  A `tm1s.cfg` beside the target that no run wrote is not replaced: the run stops.
  Targets of versions before 0.1.0a1 do not say who wrote it; move it away once.
- Not copied are `tm1rawstore.*` (a running server keeps the newest one locked)
  and timestamped backups such as `KAM.dim.20261003062946` (not part of the
  model, they hold old names), nor folders of the data directory with `.cub` or
  `.dim` files of their own, such as a server backup `TM1Backup_<time>`: the server
  loads none of them, they would keep the whole old state, and the check ignores
  what their processes name. The log names them. Stored feeders (`*.feeders`) are copied with the source's
  file times, so the server starts with them instead of rebuilding them. After
  renaming or deleting elements (also users) in a dimension of a cube with feeders
  the run drops all of them: they hold element names, stale ones gave wrong rule
  results after renaming, and they would keep deleted names. The server then
  rebuilds them at start.

Keys of the run file:

| Key | Required | Meaning |
|---|---|---|
| `source` | yes | `data` folder of the production copy. Only read. |
| `target` | yes | `data` folder of the dev environment. Must neither contain `source` nor lie inside it. |
| `steps` | no | List of steps, in this order. Empty: only copy and switch off chores. |
| `cfg` | no | Settings for the new `tm1s.cfg`. Required in it: `ServerName`, `PortNumber`, `HTTPPortNumber`, `DataBaseDirectory`, `LoggingDirectory`, all different from the source: no port and no folder of the source under either name, no folder inside the source's data folder. `StartupChores` is refused. `null` removes a line. The run then also copies `tm1s-log.properties` next to the new `tm1s.cfg`. |
| `rewrite_paths` | no | `true`: point paths in processes and cube text cells to the new server folder. Needs `cfg`. |
| `paths` | no | More folders `{"old": "new"}`, absolute Windows paths, also shares (`\\\\server\\share`). Whole path parts, ignoring case, in processes and cube text cells. Does not need `cfg`. |

Safety rules:

- Elements that rules, processes or views name are deleted only with
  `"force": true`.
- A name that appears in text files and also exists in another dimension is not
  renamed. The text does not show which dimension it means.

## Steps in detail

Each step calls the function of the same name in `tm1files/model.py`, with the
remaining keys as arguments. `match` (a regular expression over the whole name)
replaces `names` and is evaluated again on every run.

| Step | Keys | Notes |
|---|---|---|
| `remove_feeders` | `cube` (optional) | Deletes `<cube>.feeders` of the cube, without `cube` of all cubes. Not needed for correct values: the run copies feeders with the source's file times and drops them itself after renaming or deleting elements. Without the files the server rebuilds them at start, without an error. Deleting the feeders of one cube makes the server report `Persistent Feeder error` and rebuild all of them. A source without `PersistentFeeders=T` has no `.feeders`: the step then reports `0 files`. |
| `delete_elements` | `dimension`, `names` or `match`, `force`, `dim_only` | Consolidation: only the node goes. `dim_only`: see below. |
| `keep_elements` | `dimension`, `names` or `match` or `year`, `force`, `dim_only` | Keeps the names, everything below, all parents above. Often needs `force`, because text files name deleted consolidations. `dim_only`: see below. `year` (e.g. `"2026"`) keeps what is named after that year (`2026`, `2026-01`, `20260101`, `GJ2026`, `S2026_…`) and the leaves named after no period, worked out at each run. Only in a time dimension: at least half of its leaves named after periods of two or more years. In other dimensions numbers like `190405` or an account `2010` read as periods and would go with their cells, so there pick the elements with `names` or `match`. "+ Keep one year …" in the interface offers only time dimensions. |
| `delete_cells` | `cube`, `where` | `where`: `{dimension: [elements]}`, several dimensions = intersection, consolidation = everything below. Without `where`: empty the cube. |
| `delete_cube` | `cube`, `force` | Also deletes companion cubes, control entries and dimensions no other cube uses. Not for `}` cubes, except one whose dimension the source lacks (the attribute cube of a dimension deleted by hand): `--check` warns of such a cube and the interface adds this step with one click. |
| `rename_elements` | `dimension`, `mapping` | `{"old": "new"}`. New names must not exist. |
| `anonymize_elements` | `dimension`, `names` or `match`, `pattern`, `attributes`, `seed` | `pattern` with `{n}` or `{n:04d}`. `attributes`: `{attribute: pattern}`, `{name}` = new name. If not given, aliases get the new name. |
| `anonymize_attribute` | `dimension`, `attribute`, `pattern` | Text attributes only. Equal values, equal replacement. |
| `delete_clients` | `keep`, `force`, `sandboxes` | Default `keep: ["Admin"]`; a name in `keep` that is no user is an error, as is an empty `keep`. Users that rules, processes or views name only with `force`. Users added to the source later are deleted too. `sandboxes: false` also deletes the sandboxes of the kept users (they hold names from production; not checked with a server). |
| `randomize_cube` | `cube`, `seed`, `spread`, `where` | `spread` between 0 and 1, default 0.3. |

`dim_only` (`delete_elements`, `keep_elements`) changes only the dimension: the
elements go from the `.dim` files, subsets, views and attribute values, the cubes stay
as they are. That takes seconds instead of a pass over every cube of the dimension
(a customer model, keeping one year in a dimension of 14 cubes with 3.2 GB: 1.3 s instead of 46 s).
The server does not load cells of elements its dimension lacks: in memory the cubes are
small at once, values and rule results are the same as after a full delete. The files
keep those cells until the server saves a cube after a change; then the file equals that
of a full delete byte for byte (checked on the verifier). So the copy on disk stays as
large as the source and holds the deleted data: for anonymizing use the full delete. In
the interface the tick is on for a new delete step.

Order matters: a step sees the result of the steps before it. Anonymizing first
and then deleting by old name finds nothing. `run.lint` warns in such cases, but
then does not check the names; a `match` or `year` that finds nothing at its turn
gives a warning in the run.

## Browser page

`python3 -m tm1files.gui run.json [port]`, then open the printed link
`http://127.0.0.1:8765/?key=…`. Without the key from this link it refuses every
request, because other programs on the machine can reach `127.0.0.1` too. It
listens on `127.0.0.1` only and holds no logic of its own: it edits the run file
(every change is saved at once) and calls `model` and `run`.

1. **Source and target:** source, target, `tm1s.cfg`. Folds to one line once the
   model is read.
2. **Analyze model:** key figures, dimensions (largest first) and cubes, with
   search and sorting by column header. Control cubes (`}…`) appear only with the
   tick "control cubes". Before the model is read the first time, sections 2 to 5
   are dimmed. A click on a dimension opens its elements, "edit …" on a cube
   opens empty, delete cells, randomize or delete cube.
3. **Elements:** filter (empty = all, text = names containing it, `*` and `?`
   as in TM1 subsets, case does not matter, `re:` for a regular expression).
   "Delete", "Keep only" and "Anonymize" act on all matches while nothing is
   ticked (the step keeps the filter, so a later run also catches new elements),
   and on the ticked elements once some are ticked (the step keeps their names);
   the buttons say which ("Delete 80 matching", "Delete 3 ticked"). In the list,
   type a new name and "Add rename step". A click on a consolidation shows what
   is below it, to open level by level, "Hierarchies …" the dimension from its
   top; both can switch to another hierarchy. A tick there is a tick in
   the list. In the section header, for the whole
   dimension: "Rename" (paste a list), "Anonymize attribute".
4. **Steps:** a click on a step opens its dialog for changes, ↑ ↓ ✕ with "Undo".
   The check marks faulty steps red. "Users …" starts with the members of the
   administrator groups on keep and everybody else on delete.
5. **Run:** live progress, then residue search, paths pointed elsewhere, steps
   without effect, and key figures before and after. A copy or a cube file that
   takes longer than a few seconds shows its megabytes done and an estimate of
   the time left for that file; the command line prints the same lines.

**Compare versions** at the top right switches to the second view: compare two
`data` folders, such as a backup with today's state or production with the dev
environment. No server, read only. Key figures and one tab per kind: dimensions
and hierarchies (elements only in A or B, type, moved, weight; as a tree of the
changed branches or as a list), cubes (cells only in A or B, changed values, up to
50 examples each with element names), rules, processes, chores, views and subsets
(what changed in their own terms, and the line diff), other texts such as
`tm1s.cfg`, and all files. Control objects
(`}…`) are hidden until switched on. During the comparison the page shows the
state every second: MB during the byte comparison, then cube n of m with the
cells read.

If someone reordered the dimensions of a cube in TM1 (storage order), the `.cub`
stores them the other way round. The comparison converts this and shows only real
differences, with a note at the cube.

The same as code: `tm1files.compare.compare(a, b)` returns a dictionary,
`python3 -m tm1files.compare A B` writes it as JSON.

Enter confirms a dialog, Escape cancels.

## For AI agents

These rules apply to anyone who operates the tool for a person.

- **Never change the source.** All changes go through a run file into a target
  of its own. Call `model.*` directly only on a copy.
- **Never touch a running TM1 server.** Change the files of a data folder only
  when no server has loaded it. Do not start, stop or change the production
  instance over REST.
- **Read first, then change:** `tests/roundtrip.py` on the model. If it reports
  differences, run no changes on this model.
- **Check first, then run:** `python3 -m tm1files run.json --check --strict`
  (from Python `run.lint(run.load('run.json'))`). Fix errors, show warnings to
  the person.
- **Take names from the model, do not guess:** `python3 -m tm1files summary <data>`
  returns `{"cubes": [{name, bytes, cells, dimensions}], "dimensions": [{name,
  elements, types, hierarchies, cubes}]}`, cubes by file size descending
  (`bytes`, not `cells`), dimensions by name. From Python `model.elements(data, dim)` (list of name, type `n`/`c`/`s`,
  number of children) and `model.attributes(data, dim)` (`{attribute: type}`, `a` alias,
  `s` text, `n` number).
- **Do not guess `cfg` without asking:** the person names the server name, ports
  and the two Windows folders of the dev environment. If the target lies in a
  Linux folder only for a trial, still enter Windows paths; the run does not
  check that they exist.
- **`force` only after asking.** It deletes elements or cubes that rules,
  processes or views name; the server may then start with rule errors.
- **Read the log after the run:** residue search, path warnings, steps with
  `0 cells` or `0 files`.
- **Limit memory:** `prlimit --as=2000000000` in front of every Python call that
  reads model files (Linux and WSL).
- **Avoid large folders:** the `logs` folder of a TM1 server can be many GB.
  Do not read it recursively; the tool needs only `data` and `tm1s.cfg`.
- Detailed knowledge about file formats, proven server behavior and open
  questions is in `CLAUDE.md`, measurements in `docs/measurements.md`. The byte layouts are in the header comment of
  `tm1files/dim.py` and `tm1files/cub.py`.

Procedure for a task "build a dev copy of `<data>`":

0. If the source server is running, ask the person to run `SaveDataAll` there
   first. What the server holds only in memory is missing from the copy.
1. `prlimit --as=2000000000 python3 tests/roundtrip.py <data>`: every file must
   be byte-identical, otherwise stop here. Then `tests/model_check.py <data>`:
   exit code 1 means stop here, report the notes of exit code 2.
2. `prlimit --as=2000000000 python3 -m tm1files summary <data>`: look at cubes and
   dimensions, agree with the person what is deleted, anonymized and altered.
   Ask which users to keep before writing `delete_clients`: without `keep`
   only `Admin` stays, everybody else is deleted with their private folders.
3. Write the run file (sections [Run file](#run-file) and
   [Steps in detail](#steps-in-detail)). `source` points to `<data>`, `target` to
   a new folder named `data` or `Data`. Set `cfg`: with a `tm1s.cfg` next to
   `<data>` the run changes that one, without it the run writes a new one from
   `cfg` alone.
4. Repeat `… -m tm1files run.json --check --strict` until no `error:` comes.
5. `… -m tm1files run.json --strict` (the second time with `--replace`).
6. Report to the person: size before and after (lines `copied` and `done`), every
   line with `warning:`, the line `residues:`.

The person starts the TM1 server of the dev copy, not the agent.

Layout:

| File | Content |
|---|---|
| `tm1files/dim.py`, `cub.py` | Read and write `.dim` and `.cub`; cubes also as a stream. |
| `tm1files/text.py` | Find and replace names in rules, processes, views and uploaded `.xlsx`. |
| `tm1files/model.py` | Changes across a whole data folder (the steps), analysis, residue search. |
| `tm1files/run.py` | Run file: check (`check`, `lint`), copy, steps, `tm1s.cfg`, paths. |
| `tm1files/__main__.py` | Command line: run, `--check`, `--strict`, `summary`. |
| `tm1files/compare.py` | Compare two data folders, read only. |
| `tm1files/objects.py` | What a text file is (rule, process, chore, view, subset) and what changed in it, for the comparison. |
| `tm1files/gui.py`, `gui.html` | Browser page. |
| `tests/` | Demo model, round trip, changes, run file and command line, comparison, browser page, server check. |
| `probe/inv.py` | Inventory of a data folder as text: dimensions with element count and types, cubes. |
| `examples/demo.json` | Complete example run file for the demo model of `tests/fixture.py`. |

## Your own model

Nothing has to run beforehand. The source is only read and may be running; the
copy is then a snapshot taken during operation. For a clean state, run
`SaveDataAll` in the source first.

On Windows, leave out `prlimit` and give Windows paths everywhere (`\\` in JSON).

0. First probe: can the tool read the model? The round trip reads every `.dim`
   and `.cub`, writes it again in memory and compares the bytes. It changes
   nothing. If it reports a file as different or unreadable, the format of this
   model is not covered yet; then run no changes on it.

   ```bash
   prlimit --as=2000000000 python3 tests/roundtrip.py /mnt/c/TM1Server/MyModel/Data
   ```

   Second probe: do the changes work on this model? The model check runs a few
   changes on a temporary copy and checks the result against the source (see
   [What is proven](#what-is-proven)). Exit code 1 means: run no changes on this
   model; 2 means: passed, read the notes.

   ```bash
   prlimit --as=2000000000 python3 tests/model_check.py /mnt/c/TM1Server/MyModel/Data
   ```

1. Look at the model: cubes by size, dimensions and which cubes use them.

   ```bash
   prlimit --as=2000000000 python3 -m tm1files summary /mnt/c/TM1Server/MyModel/Data | less
   ```

2. Create a run file, for example `examples/mymodel.local.json` (`*.local.json` is not in Git):

   ```json
   {
    "source": "/mnt/c/TM1Server/MyModel/Data",
    "target": "/mnt/c/TM1Server/MyModel_dev/Data",
    "steps": [
     {"step": "delete_cells", "cube": "MyCube", "where": {"Years": ["2023", "2024"]}}
    ],
    "cfg": {"ServerName": "MyModel_dev", "PortNumber": 12030, "HTTPPortNumber": 8040,
            "DataBaseDirectory": "C:\\TM1Server\\MyModel_dev\\Data",
            "LoggingDirectory": "C:\\TM1Server\\MyModel_dev\\Logs",
            "IPAddressV4": "127.0.0.1"},
    "rewrite_paths": true,
    "paths": {"D:\\TM1Data\\MyModel": "D:\\TM1Data\\MyModel_dev"}
   }
   ```

   - `source` and `target` are paths as the tool sees them (under WSL `/mnt/c/…`)
     and point to the data folder itself.
   - The run reads the source's `tm1s.cfg` from the folder above `source` and
     writes the new one into the folder above `target`. Without a source
     `tm1s.cfg` it starts from an empty one; `rewrite_paths` then is refused.
   - The TM1 server reads the paths in `cfg`, so they are Windows paths (`\\` in
     JSON).
   - Server name, both ports and both folders must differ from the source. Choose
     free ports, not those of another instance.

3. Check first (`… -m tm1files examples/mymodel.local.json --check`), then start
   the run: `prlimit --as=2000000000 python3 -m tm1files examples/mymodel.local.json`
   (or open the same file in the browser page).

4. Start the dev server. Create the folder from `LoggingDirectory` first (on
   Windows the run creates it if it belongs right beside the target). Before
   every start, delete `tm1s.log` in it, otherwise `tm1s.exe` waits in a window
   for a recovery question.

   ```bash
   mkdir -p /mnt/c/TM1Server/MyModel_dev/Logs
   powershell.exe -NoProfile -Command "Start-Process 'C:\Program Files\ibm\tm1_64\bin64\tm1s.exe' -ArgumentList '-z','C:\TM1Server\MyModel_dev' -WindowStyle Minimized"
   ```

   Ready when `tm1server.log` contains the line `TM1 Server is ready`. Compare
   errors in the log with the source: they are often there already (missing
   `.dim`, duplicate `.blob`).

## What is proven

Reading and writing back every `.dim` and `.cub` is proven byte for byte on seven
v11 models (more than 2000 files). The changes were checked against a real TM1
server on a synthetic demo model (98 cubes, 1.8 million cells; not included).

The server checks were made with a second TM1 instance (`tests/server_check.py`,
70 checks). It loads the written files and is queried over REST.
`tests/verifier.py` and `tests/server_check.py` are tailored to the development
machine and its demo model, which is not included. Server folder, port, source
and `tm1s.exe` can be set through the environment variables
`TM1DB_VERIFIER_DIR`, `TM1DB_VERIFIER_PORT`, `TM1DB_VERIFIER_SOURCE` and
`TM1DB_TM1S_EXE` (see the head of `tests/verifier.py`); the checks themselves
still name elements of the demo model:

- Deleted and renamed elements: the server starts without errors. All stored
  values are under the new name, the server does not know the old names.
- Accounts renamed that rules, a process and views name: all values the server
  calculates stay the same (about 91,000 cells), also where rules read the account through an attribute.
- Anonymized customers and staff, all users but two deleted: the rule results stay
  the same, the kept users have their groups, a deleted user cannot log in.
- When the server saves a cube we wrote again, header and element tables match
  our file.
- The demo run file as a whole starts with its own `tm1s.cfg` under a new server
  name, all chores inactive, processes read from the dev environment's folder.

Offline gates without a TM1 server. `roundtrip.py` and `model_check.py` take the
`data` folder of a real model; the other four build the demo model of
`tests/fixture.py` in a temporary folder and need no argument. The demo model
comes from the tool's own writers: it proves the logic quickly and anywhere, the
two checks on real models prove format and changes on real files.

`model_check.py` picks its own subjects from the model: four leaves of the
dimension most cubes use (holding cells, named by no rule, process or view, by no
other dimension and by no attribute value), a cube to randomize, a cube in which
to delete the cells of one element, and all users except `Admin`. It runs these
changes on a temporary copy and checks: every `.dim` and `.cub` of the result
reads back byte for byte; the dimension and its hierarchies lost or renamed
exactly these names; every cube with the dimension holds the same cells by
element name, minus the deleted ones; the randomized cube has the same cells with
values within the spread; the other cube lost exactly the chosen cells; all other
cubes are unchanged; only `Admin` is left of the users; chores are inactive.
Names that the residue search still finds are printed as notes (exit code 2).
On six v11 models it passed; on three of them the notes showed element names in
subsets (`.sub`) and older views (`.vue`). Renaming and deleting follow these
since then, except deleted names inside MDX.

```bash
prlimit --as=2000000000 python3 tests/roundtrip.py /path/to/model/data   # read every .dim/.cub and write it back byte-identical
prlimit --as=2000000000 python3 tests/model_check.py /path/to/model/data # changes on a copy of a real model, checked against it
prlimit --as=2000000000 python3 tests/edit.py          # changes on the demo model
prlimit --as=2000000000 python3 tests/gui_check.py     # run file, command line, GUI server
prlimit --as=2000000000 python3 tests/compare_check.py # comparison of two states
python3 tests/ui_check.py [screenshot folder]           # click through the browser page with Playwright
```

## Limits

- TM1 v11 only. Reading and writing is proven on seven models, the changes offline
  on six (`tests/model_check.py`), against a TM1 server in full only on the demo model.
  Of the older formats the tool reads and writes only `.cub` with magic `0x578`.
  It does not read the others (IBM samples: `.cub` `0x521`, `.dim` `0xA7C`); the
  round trip reports such files.
- Rules that build names at run time (`'MG_' | !Company`) are invisible to the
  static search. Anonymizing consolidations is therefore risky. The browser page
  warns about it.
- In uploaded Excel workbooks the tool replaces names in the XML. It only checks
  that zip and XML are valid afterwards, not that Excel opens them.
- `rewrite_paths` and `paths` replace only whole, fixed folders. Paths that TI
  code builds at run time, and folders not listed in `paths`, stay. The run does
  not report other folders.
- In the copy the kept users keep their production passwords. The source's `tm1s.cfg` listens on all addresses
  (`IPAddressV4=0.0.0.0`). The dev environment therefore belongs in a protected
  network, or `IPAddressV4` is set in `cfg`.
- Without `seed` the new names follow the order in the `.dim` (`CUSTOMER_0049` was the 49th customer). With `seed` (the default in the browser page) the assignment is shuffled and still the same on every run.
- Free-text attributes with people or companies (`Manager`, `Supplier`) have to be chosen by hand (`anonymize_attribute`). The tool does not detect them on its own.
- Changes and residue search read cubes as a stream; memory does not depend on the
  number of cells (a 1.4 GB cube with 51 million cells, the whole run under 2 GB).
  The summary counts all cells, also in large cubes. For a 4.4 GB model with 124
  million cells, reading the model in the browser page therefore takes about a
  minute; meanwhile the page shows which cube it is counting.

## License

MIT, see [LICENSE](LICENSE). The software is provided without any warranty, use it
at your own risk.

Unofficial and not affiliated with IBM. IBM, TM1 and Planning Analytics are
trademarks of IBM Corp.

Changes: [CHANGELOG.md](CHANGELOG.md). Contributing: [CONTRIBUTING.md](CONTRIBUTING.md).
Security problems: [SECURITY.md](SECURITY.md).
