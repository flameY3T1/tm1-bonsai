"""A run: copy a data directory, then apply steps to the copy. Same file, same result.

Run file (JSON), paths relative to the run file:

    {"source": "prod-copy/demo/data",
     "target": "out/demo_dev/data",
     "steps": [
       {"step": "delete_elements", "dimension": "Customer", "match": "C_AT_.*"},
       {"step": "keep_elements", "dimension": "Product", "names": ["L_CITY"]},
       {"step": "delete_cells", "cube": "Sales", "where": {"Version": ["FC1"]}},
       {"step": "delete_cube", "cube": "zz_scratch"},
       {"step": "rename_elements", "dimension": "Customer", "mapping": {"C_DE_0050": "CUSTOMER_1"}},
       {"step": "randomize_cube", "cube": "Sales", "seed": "dev", "spread": 0.3}]}

Each step calls the function of the same name in `tm1files.model` with the
remaining keys. `match` selects the elements of the main hierarchy whose whole
name matches the regular expression, so a repeated run still works after new
elements arrive in production. Deleting a consolidation removes only that node:
the elements below it stay with their data. keep_elements deletes everything else:
what it names, the elements below and the parents above them stay.

       {"step": "anonymize_elements", "dimension": "Customer", "match": "C_.*",
        "pattern": "CUSTOMER_{n:04d}", "attributes": {"Description": "Customer {n}"}},
       {"step": "delete_clients", "keep": ["Admin"]},
       {"step": "anonymize_attribute", "dimension": "CostCenter", "attribute": "Manager", "pattern": "Person {n}"}

Every run sets all chores of the copy inactive. With the optional key `cfg`, the
run also writes `tm1s.cfg` next to the target: the source's `tm1s.cfg` with these
settings, without `StartupChores`, null removes a setting.
A source without `tm1s.cfg` beside its data folder gets one from these settings alone.
With `"rewrite_paths": true` processes and cube text cells that name the source
server's folder are changed to name the target's (the parent folders of both
DataBaseDirectory). `"paths": {"D:\\\\TM1Data\\\\prod": "D:\\\\TM1Data\\\\dev"}` does the
same for other folders, also shares (`\\\\\\\\server\\\\share`), with or without cfg.
`cfg` must name the Windows paths and a server name and ports other than the source's:

    "cfg": {"ServerName": "demo_dev", "PortNumber": 12011, "HTTPPortNumber": 8026,
            "DataBaseDirectory": "C:\\\\TM1\\\\demo_dev\\\\data",
            "LoggingDirectory": "C:\\\\TM1\\\\demo_dev\\\\logs", "AuditLogOn": "F"}

    python3 -m tm1files run.json [--replace]
"""
import collections
import inspect
import json
import ntpath
import os
import re
import shutil
import stat
import time

from . import compare, cub, dim, model, text

STEPS = ('remove_feeders', 'delete_elements', 'keep_elements', 'delete_cells', 'delete_cube', 'rename_elements', 'randomize_cube',
         'anonymize_elements', 'delete_clients', 'anonymize_attribute')
MARKER = '.tm1-bonsai'  # written into every target; only such a target may be replaced
LOG_OURS = b'tm1s-log.properties written by the run\n'  # line in MARKER; without it the file beside the target is not ours to replace
CFG_OURS = b'tm1s.cfg written by the run\n'  # the same for tm1s.cfg
CFG_REQUIRED = ('ServerName', 'PortNumber', 'HTTPPortNumber', 'DataBaseDirectory', 'LoggingDirectory')


def load(path):
    with open(path, encoding='utf-8-sig') as f:  # PowerShell 5.1 writes a BOM
        spec = json.load(f)
    base = os.path.dirname(os.path.abspath(path))
    for key in ('source', 'target'):
        spec[key] = os.path.normpath(os.path.join(base, spec[key]))
    return spec


def matching(data, dimension, pattern, leaves=True):
    rx = re.compile(pattern)
    return [n for n, t, _ in model.elements(data, dimension) if (t != 'c' or not leaves) and rx.fullmatch(n)]


def _read(path):
    with open(path, 'rb') as f:
        return f.read()


def _write(path, raw):
    with open(path, 'wb') as f:
        f.write(raw)


def _stage(publish, path, raw):
    """Write the new content of path to a file of its own beside it and note that in publish
    ({path: that file}). Never into a file that exists: it is not ours."""
    n = 0
    while True:
        tmp = f'{path}.partial{n or ""}'
        try:
            f = open(tmp, 'xb')
            break
        except FileExistsError:
            n += 1
    publish[path] = tmp
    with f:
        f.write(raw)


def _key(line):
    """Lower-case setting name of a tm1s.cfg line, None for comments and other lines."""
    if line.lstrip().startswith(b'#') or b'=' not in line:
        return None
    return line.split(b'=', 1)[0].strip().decode('latin-1').lower()


def cfg_values(raw):
    """{lower-case name: value} of tm1s.cfg bytes, the last line wins as in TM1."""
    return {_key(line): line.split(b'=', 1)[1].strip().decode('latin-1') for line in raw.splitlines() if _key(line)}


def configure(raw, settings):
    """tm1s.cfg bytes with settings applied, names case-insensitive. A setting replaces
    its first line and drops repeats, a missing one is appended, None removes it.
    All other bytes stay as they are."""
    want = {k.lower(): (k, v) for k, v in settings.items()}
    eol = b'\r\n' if b'\r\n' in raw else b'\n'
    lines, done = [], set()
    for line in raw.split(eol):
        k = _key(line)
        if k not in want:
            lines.append(line)
        elif k not in done:
            done.add(k)
            if want[k][1] is not None:
                lines.append(f'{want[k][0]}={want[k][1]}'.encode('latin-1'))
    tail = [f'{n}={v}'.encode('latin-1') for k, (n, v) in want.items() if k not in done and v is not None]
    at = len(lines) - 1 if lines and lines[-1] == b'' else len(lines)  # before the final line break
    return eol.join(lines[:at] + tail + lines[at:])


def deactivate_chores(data):
    """Set every chore in data inactive (line `533,1`, as the server reads it). Returns the changed chores."""
    changed = []
    for name in sorted(os.listdir(data)):
        if name.lower().endswith('.cho'):
            p = os.path.join(data, name)
            raw = _read(p)
            eol = b'\r\n' if b'\r\n' in raw else b'\n'
            new = eol.join(b'533,0' if line.lstrip(b'\xef\xbb\xbf') == b'533,1' else line for line in raw.split(eol))
            if new != raw:
                _write(p, new)
                changed.append(name[:-4])
    return changed


def missing_groups(data):
    """Write `}Groups.dim` when cubes use `}Groups` but the file is missing (a data folder put together
    from single cubes): the server then stops at start in a window `TM1 Error`. The groups are those the
    cubes name, in the order first seen. Returns them, [] when nothing was written."""
    path = os.path.join(data, '}Groups.dim')
    if os.path.exists(path):
        return []
    groups = {}
    for f in sorted(os.listdir(data)):
        p = os.path.join(data, f)
        if f.lower().endswith('.cub') and '}Groups' in {d for d, _ in cub.read_dims(p)}:
            h = cub.read_head(p)
            for n, _ in sorted(h.tables[[d for d, _ in h.dims].index('}Groups')], key=lambda t: t[1]):
                groups.setdefault(n, None)
    if groups:
        _write(path, dim.write(dim.Dim('}Groups', [dim.Element(n, 'n', []) for n in groups])))
    return list(groups)


WINDOWS_ABSOLUTE = re.compile(r'^([A-Za-z]:\\|\\\\)')
SPELLINGS = (str, lambda p: p.replace('\\', '\\\\'), lambda p: p.replace('\\', '/'))  # a Windows path as written, escaped, with slashes
ODBC = re.compile(rb'^(\xef\xbb\xbf)?562,"ODBC"|ODBCOpen', re.M | re.I)  # data source type, or a connection in TI code


def _path_rx(*folders, text=False):
    # the folders as whole path parts: demo must not hit demo_dev; longest first, so a subfolder wins
    alt = '|'.join(re.escape(f) for f in sorted(folders, key=len, reverse=True))
    rx = '(' + alt + r')(?=[\\/"\'\r]|$)'  # \r: $ in re.M stops before \n only
    return re.compile(rx if text else rx.encode('utf-8'), re.I | re.M)


def _names_folder(path, rx, folders):
    # shortcut: a piece that ends right after the folder counts as a hit ($ at its end); harmless, the rewrite checks each cell
    # lowered substring test first: the case-insensitive expression alone reads only about 100 to 200 MB/s
    low = [f.encode('utf-8').lower() for f in folders]
    return any(any(f in lowered for f in low) and rx.search(buf) for buf in model._pieces(path) for lowered in [buf.lower()])


def rewrite_paths(data, mapping):
    """Replace each folder ({old: new}) in processes and in text cells of cubes (paths in
    control cubes), as a whole path part and ignoring case, in one pass: data sources and
    TI code then point into the dev server. Returns {process or cube file: count}."""
    key = {o.lower(): n for o, n in mapping.items()}
    rx, srx = _path_rx(*mapping), _path_rx(*mapping, text=True)
    changed = {}
    for name in sorted(os.listdir(data)):
        p = os.path.join(data, name)
        if name.lower().endswith('.pro'):
            out, count = rx.subn(lambda m: key[m.group(1).decode('utf-8').lower()].encode('utf-8'), _read(p))
            if count:
                _write(p, out)
                changed[name[:-4]] = count
        elif name.lower().endswith('.cub') and _names_folder(p, rx, mapping):
            hits = []

            def cell(co, v):
                if isinstance(v, str):
                    v, k = srx.subn(lambda m: key[m.group(1).lower()], v)
                    hits.append(k)
                return co, v
            cub.rewrite(p, lambda c: cell)
            if sum(hits):
                changed[name] = sum(hits)
    return changed


def _cfg_paths(spec):
    src, dst = os.path.abspath(spec['source']), os.path.abspath(spec['target'])
    return os.path.join(os.path.dirname(src), 'tm1s.cfg'), os.path.join(os.path.dirname(dst), 'tm1s.cfg')


def _listening(spec):
    """Ports of the target's tm1s.cfg (and of cfg) on which something answers on this machine:
    a server still running on the target holds its files, and the swap at the end of the run
    would fail after all the work."""
    import socket
    path = _cfg_paths(spec)[1]
    values = cfg_values(_read(path)) if os.path.isfile(path) else {}
    ports = {values.get(k) for k in ('portnumber', 'httpportnumber')} | {str(spec.get('cfg', {}).get(k, '')) for k in ('PortNumber', 'HTTPPortNumber')}
    out = []
    for port in sorted(x for x in ports if x and x.isdigit()):
        with socket.socket() as so:
            so.settimeout(0.3)
            if so.connect_ex(('127.0.0.1', int(port))) == 0:
                out.append(port)
    return out


def _elements_elsewhere(data, names):
    """{name: [dimensions]} for those of the names that are still elements of a dimension of the
    copy, compared as text.key: another dimension's element of the same name, not a residue."""
    want = {text.key(n): n for n in names}
    out = {}
    for f in sorted(os.listdir(data)):
        if f.lower().endswith('.dim') and want:
            for e, _, _ in dim.entries(os.path.join(data, f)):
                if (n := want.get(text.key(e))) is not None:
                    out.setdefault(n, []).append(f[:-4])
    return out


def _cfg_source(path):
    """The source's tm1s.cfg, or an empty one for a bare data folder: the run's cfg then is all of it."""
    return _read(path) if os.path.isfile(path) else b'[TM1S]\r\n'


def _size(data, skip=()):
    """Bytes below data, without its folders named in skip."""
    total = 0
    for f, ds, ns in os.walk(data):
        if f == data:
            ds[:] = [d for d in ds if d not in skip]
        total += sum(os.path.getsize(os.path.join(f, n)) for n in ns)
    return total


def _real(path):
    # casefold: on a Windows drive seen from WSL (/mnt/c) normcase does nothing, but the folder ignores case
    return os.path.normcase(os.path.realpath(path)).casefold()


def _same(a, b):
    """Whether two paths are the same place, also through links and other names of a drive."""
    return _real(a) == _real(b) or os.path.exists(a) and os.path.exists(b) and os.path.samefile(a, b)


def _inside(path, folder):
    """Whether path is folder or lies in it."""
    p = os.path.realpath(path)
    while not _same(p, folder):
        if os.path.dirname(p) == p:
            return False
        p = os.path.dirname(p)
    return True


def _windows(path):
    """A folder of tm1s.cfg in one spelling, to compare it: `C:/TM1/x/../demo/` is `c:\\tm1\\demo`."""
    return ntpath.normpath(str(path)).rstrip('\\').lower() if path else ''


def _check_cfg(spec):
    """Raise ValueError for a cfg with which the copy would meet the source."""
    if not isinstance(spec['cfg'], dict):
        raise ValueError('cfg must be an object of settings')
    cfg = {k.lower(): v for k, v in spec['cfg'].items()}
    missing = [k for k in CFG_REQUIRED if cfg.get(k.lower()) in (None, '')]
    if missing:
        raise ValueError(f'cfg must set {", ".join(missing)}, else the copy starts with the settings of the source')
    if cfg.get('startupchores'):
        raise ValueError('cfg must not set StartupChores: the copy starts without chores')
    cfg_src, cfg_dst = _cfg_paths(spec)
    if _same(os.path.dirname(cfg_src), os.path.dirname(cfg_dst)):
        raise ValueError(f'source and target share {cfg_src}, give the target its own parent folder')
    if spec.get('rewrite_paths') and not os.path.isfile(cfg_src):
        raise ValueError(f'rewrite_paths needs the source\'s tm1s.cfg for its DataBaseDirectory: {cfg_src}')
    old = cfg_values(_cfg_source(cfg_src))
    # either folder and either port of the source collides, whichever setting names it
    ports = {k: str(cfg[k.lower()]).strip() for k in ('PortNumber', 'HTTPPortNumber')}
    if not all(p.isdecimal() for p in ports.values()) or len({int(p) for p in ports.values()}) < 2:
        raise ValueError(f'cfg must set two different port numbers, not {", ".join(f"{k} {p}" for k, p in ports.items())}')
    old_ports = {int(v) for k in ports if (v := old.get(k.lower(), '')).isdecimal()}
    folders = {k: _windows(cfg[k.lower()]) for k in ('DataBaseDirectory', 'LoggingDirectory')}
    old_folders = {_windows(old.get(k.lower())) for k in folders} - {''}
    same = ['ServerName'] if str(cfg['servername']).strip().lower() == old.get('servername', '').lower() else []
    same += [k for k, p in ports.items() if int(p) in old_ports] + [k for k, p in folders.items() if p in old_folders]
    if same:
        raise ValueError(f'cfg sets {", ".join(same)} as in the source, the copy would collide with it')
    data = _windows(old.get('databasedirectory'))
    for k, p in folders.items():
        here = str(cfg[k.lower()])  # a path of this machine, on Windows also the server's
        if data and p.startswith(data + '\\') or os.path.isabs(here) and _inside(here, spec['source']):
            raise ValueError(f'cfg sets {k} inside the source\'s data folder: {here}')


def check(spec):
    """Raise ValueError for a run file that must not run."""
    src, dst = os.path.abspath(spec['source']), os.path.abspath(spec['target'])
    if not os.path.isdir(src):
        raise ValueError(f'source is not a directory: {src}')
    # run() also builds in <target>.partial and keeps <target>.old: both get deleted, so neither may hold the source
    for p in (dst, dst + '.partial', dst + '.old'):
        if _inside(src, p) or _inside(p, src):
            raise ValueError(f'source and {p} must not contain each other: a run builds in <target>.partial and keeps <target>.old')
    for i, s in enumerate(spec.get('steps', []), 1):
        if s.get('step') not in STEPS:
            raise ValueError(f'step {i}: unknown step {s.get("step")!r}, known: {", ".join(STEPS)}')
        if 'match' in s and s['step'] not in ('delete_elements', 'keep_elements', 'anonymize_elements'):
            raise ValueError(f'step {i}: match only works with delete_elements, keep_elements and anonymize_elements')
        if 'year' in s and (s['step'] != 'keep_elements' or 'match' in s or 'names' in s):
            raise ValueError(f'step {i}: year only works with keep_elements, instead of names and match')
    paths = spec.get('paths', {})
    if not isinstance(paths, dict) or not all(
            isinstance(o, str) and isinstance(n, str) and WINDOWS_ABSOLUTE.match(o) and WINDOWS_ABSOLUTE.match(n)
            and o.rstrip('\\/').lower() != n.rstrip('\\/').lower() for o, n in paths.items()):
        raise ValueError(r'paths must map absolute Windows folders to other ones: {"D:\\TM1Data\\prod": "D:\\TM1Data\\dev"}')
    if spec.get('rewrite_paths') and 'cfg' not in spec:
        raise ValueError('rewrite_paths needs cfg: the new folder comes from its DataBaseDirectory')
    if 'cfg' in spec:
        _check_cfg(spec)


def _copy_with_time(s, d):
    shutil.copyfile(s, d)
    st = os.stat(s)
    os.utime(d, ns=(st.st_atime_ns, st.st_mtime_ns))


class _Meter:
    """Progress lines for work that runs long: 'progress: <what>: <n> of <m> MB, about .. left',
    at most every EVERY seconds, so only work that takes longer shows up at all. The time left
    is that of the current file (or of the copy), not of the run: copying and parsing cells
    go at very different speeds."""
    EVERY = 3

    def __init__(self, log):
        self.log, self.last, self.what, self.start, self.done = log, time.monotonic(), None, 0, 0

    def __call__(self, what, done, total):
        now = time.monotonic()
        if what != self.what or done < self.done:  # another file, or the same one read again
            self.what, self.start = what, now
        self.done = done
        if now - self.last >= self.EVERY:
            self.last = now
            self.log(f'progress: {what}: {done / 1e6:,.0f} of {total / 1e6:,.0f} MB' + model.remaining(self.start, done, total))


def _stale_feeders(work, renamed):
    """Cubes with stored feeders that hold a renamed dimension or one that lost elements. Their
    feeders keep the old names: after a rename on the verifier they fed too little and rule results
    came out wrong, without an error; after a delete they only hold the deleted names (a deleted
    user's name in a file). Deleting only those files does not help: the server then rebuilds all
    feeders anyway."""
    out = []
    for f in sorted(os.listdir(work)):
        p = os.path.join(work, f[:-len('.feeders')] + '.cub')
        if renamed and f.lower().endswith('.feeders') and os.path.isfile(p) and {d for d, _ in cub.read_dims(p)} & renamed:
            out.append(f[:-len('.feeders')])
    return out


def _source_times(src, work):
    """Give every file of the copy the modification time of its source file. With other times the
    server rejects stored feeders (`Persistent Feeder error`) and rebuilds all of them, which takes
    long on large models. Our steps never add cells, so the stored feeders at most feed too much.
    Returns the number of files whose time changed."""
    n = 0
    for folder, _, files in os.walk(work):
        for f in files:
            p = os.path.join(folder, f)
            q = os.path.join(src, os.path.relpath(p, work))
            try:  # one stat instead of isfile and stat: each costs about 1 ms on /mnt/c
                theirs = os.stat(q)
            except FileNotFoundError:
                continue
            if stat.S_ISREG(theirs.st_mode):
                t, mine = theirs.st_mtime_ns, os.stat(p)
                if mine.st_mtime_ns != t:
                    os.utime(p, ns=(mine.st_atime_ns, t))
                    n += 1
    return n


RESIDUES_LISTED = 100  # names listed one per line; above that the files with the most names come first


def _residue_lines(left):
    """The lines under 'residues:': one per name with its first files; above RESIDUES_LISTED
    names first the files that hold the most of them, then the first names only.
    A name of one or two characters is marked: its hits are often other text."""
    def line(n, fs):
        short = ' (short name, hits may be other text)' if len(n) <= 2 else ''
        return f'\n  {n}{short}: {", ".join(fs[:3])}' + (f' and {len(fs) - 3} more' if len(fs) > 3 else '')
    names = sorted(left.items())
    if len(names) <= RESIDUES_LISTED:
        return ''.join(line(n, fs) for n, fs in names)
    per = collections.Counter(f for fs in left.values() for f in fs)
    top = per.most_common(10)
    return ('\n  most names in: ' + ', '.join(f'{f} {k}' for f, k in top) + (f' and {len(per) - 10} more files' if len(per) > 10 else '')
            + ''.join(line(n, fs) for n, fs in names[:RESIDUES_LISTED]) + f'\n  and {len(names) - RESIDUES_LISTED} more names')


def broken_cubes(spec, broken):
    """broken (model.cubes_without_dimension of the source) without the cubes a delete_cube step of spec removes."""
    deleted = {s.get('cube') for s in spec.get('steps', []) if s.get('step') == 'delete_cube'}
    return {c: lost for c, lost in broken.items() if c not in deleted}


def where(i):
    """How lint's step number reads in a message: 0 is the source itself."""
    return f'step {i}' if i else 'source'


def lint(spec, broken=None):
    """[(step number, 'error' | 'warning', text)] for steps that would fail or make little
    sense, checked against the source before anything is copied. Names in a dimension
    that an earlier step renames or deletes are not checked: they refer to that later state.
    broken: model.cubes_without_dimension of the source, when the caller has it already."""
    src = os.path.abspath(spec['source'])
    out = []
    if not os.path.isdir(src):
        return out
    cubes = {os.path.basename(p)[:-4] for p in model._cube_files(src)}
    if broken is None:
        broken = model.cubes_without_dimension(src)
    for c, lost in broken_cubes(spec, broken).items():  # step 0: the source itself
        out.append((0, 'warning', f'cube {c} needs dimension {", ".join(lost)}, which the source lacks: the server logs an error at start and its names count as residues; '
                                  f'remove it with {{"step": "delete_cube", "cube": "{c}"}}'))
    cfg = spec.get('cfg')
    if isinstance(cfg, dict):  # check() refuses the rest
        old, new = cfg_values(_cfg_source(_cfg_paths({'target': src, **spec})[0])), {k.lower(): v for k, v in cfg.items()}
        vague = [f'{k} {v}' for k in ('DataBaseDirectory', 'LoggingDirectory') for v in (old.get(k.lower()), new.get(k.lower())) if v and not WINDOWS_ABSOLUTE.match(str(v))]
        if vague:
            out.append((0, 'warning', f'folders of tm1s.cfg not compared with those of cfg, not absolute Windows paths: {", ".join(vague)}'))
    changed, gone, emptied, randomized = {}, {}, {}, {}  # name -> number of the step that did it
    removed = [os.path.join(src, n) for n in compare.model_copies(src)]  # files and folders that earlier steps remove, or no run copies: what they mention counts no more

    def names_known(i, dimension, names, main_only=False):
        if dimension in changed:
            out.append((i, 'warning', f'names in {dimension} refer to the state after step {changed[dimension]}, not checked'))
            return
        if main_only:  # keep_elements and anonymize_elements take names of the main hierarchy only
            missing = sorted(set(names) - dim.has(os.path.join(src, dimension + '.dim'), names))
            if missing:
                out.append((i, 'error', f'not in the main hierarchy of {dimension}: {missing[:5]}'))
            return
        try:
            model._check_known(src, dimension, names)
        except KeyError as e:
            out.append((i, 'error', str(e).strip('"')))

    for i, s in enumerate(spec.get('steps', []), 1):
        step = s.get('step')
        if step not in STEPS:
            continue  # check() names it
        earlier = set(changed)
        args = {k: ('names' if k in ('match', 'year') else k) for k in s if k != 'step'}
        try:
            inspect.signature(getattr(model, step)).bind('data', **{v: None for v in args.values()})
        except TypeError as e:
            out.append((i, 'error', f'{step}: {e}'))
            continue
        cube, dimension = s.get('cube'), s.get('dimension')
        if cube is not None:
            if cube in gone:
                out.append((i, 'error', f'cube {cube} is deleted in step {gone[cube]}'))
                continue
            if cube not in cubes:
                out.append((i, 'error', f'no cube {cube} in the source'))
                continue
            if step == 'delete_cube' and cube.startswith('}') and cube not in broken:
                out.append((i, 'error', f'{cube} is a control cube: it goes with its dimension or cube'))
                continue
            dims = [d for d, _ in cub.read_dims(os.path.join(src, cube + '.cub'))]
            for d, names in (s.get('where') or {}).items():
                if d not in dims:
                    out.append((i, 'error', f'{d} is not a dimension of {cube}'))
                else:
                    names_known(i, d, names)
            if step in ('delete_cells', 'randomize_cube') and cube in emptied:
                out.append((i, 'warning', f'{cube} is emptied in step {emptied[cube]}, nothing left to change'))
            if step == 'randomize_cube':
                if cube in randomized:
                    out.append((i, 'warning', f'{cube} is randomized in step {randomized[cube]} already, the values change twice'))
                randomized[cube] = i
                spread = s.get('spread', 0.3)
                if isinstance(spread, bool) or not isinstance(spread, (int, float)) or not 0 < spread < 1:
                    out.append((i, 'error', 'spread must be between 0 and 1'))
            if step == 'delete_cells' and not s.get('where'):
                emptied[cube] = i
            if step == 'delete_cube':
                gone[cube] = i
        if dimension is not None:
            if not os.path.isfile(os.path.join(src, dimension + '.dim')):
                out.append((i, 'error', f'no dimension {dimension} in the source'))
                continue
            if 'match' in s:
                try:
                    re.compile(s['match'])
                    if dimension not in changed and not matching(src, dimension, s['match'], leaves=False):
                        out.append((i, 'error' if step == 'keep_elements' else 'warning', f'pattern {s["match"]} matches nothing in {dimension}'))
                except re.error as e:
                    out.append((i, 'error', f'pattern {s["match"]}: {e}'))
            if 'year' in s and dimension not in changed:
                try:
                    if not model.year_names(src, dimension, s['year']):
                        out.append((i, 'error', f'no element of {dimension} is named after the year {s["year"]}'))
                except ValueError as e:
                    out.append((i, 'error', str(e)))
            names = s.get('names') or list(s.get('mapping') or {})
            if names:
                names_known(i, dimension, names, main_only=step in ('keep_elements', 'anonymize_elements'))
            if step == 'anonymize_attribute' and s.get('attribute') not in model.attributes(src, dimension):
                out.append((i, 'error', f'{dimension} has no attribute {s.get("attribute")}'))
            if step in ('rename_elements', 'anonymize_elements', 'delete_elements', 'keep_elements'):
                changed[dimension] = i
        if step == 'delete_clients':
            keep = s.get('keep', list(model.KEEP))
            users = {text.key(n): n for n in model.users(src)}  # delete_clients ignores case and spaces
            if users:
                names_known(i, '}Clients', [users.get(text.key(k), k) for k in keep], main_only=True)
            elif [f for f in os.listdir(src) if f.lower().endswith('.cub') and '}Clients' in {d for d, _ in cub.read_dims(os.path.join(src, f))}]:
                out.append((i, 'error', 'the source has cubes over }Clients but no }Clients.dim'))
            else:
                out.append((i, 'warning', 'the source has no }Clients.dim: no users to delete'))
            if not keep:
                out.append((i, 'error', 'keep is empty: no user would be left'))
            changed['}Clients'] = i
        if not any(j == i and kind == 'error' for j, kind, _ in out):
            out += _named(src, i, step, s, earlier, removed)
            if step == 'delete_cube':
                removed += model._cube_mentions(src, cube)[1]
            elif step == 'delete_clients':
                keep = {text.key(k) for k in s.get('keep', model.KEEP)}
                removed += model._private_folders(src, keep, {text.key(n) for n in model.users(src)} - keep, dry=True)
    return out


RULES_NAME = 'rule formulas, or areas with a set that also names what stays, name what this step deletes: the server skips those statements, so the cells they calculate change, and logs an error (started as a program, not as a service, it waits in a TM1 Error window first)'
RULE_AREAS = 'rule areas name what this step deletes: the server skips those statements, which only calculated cells that are gone, and logs an error (started as a program, not as a service, it waits in a TM1 Error window first)'
_STRING_OP = r'@(?:<>|<=|>=|[<>=])'  # a quoted text right after or before a string comparison is no element
STRING_BEFORE, STRING_AFTER = re.compile(_STRING_OP + r'\s*$'), re.compile(r'\s*' + _STRING_OP)


def _rules(said, own='', dimension=None):
    """({'Sales.rux (1800)'} in rule areas, {…} in formulas) for every rule in {name: [(file,
    line number)]}, without the file named own. An area is the leading [...] of a statement
    line before its `=` (also when that is on the next line); every feeder counts as one (a skipped feeder feeds nothing that stays).
    Comment lines do not count, nor does an area of a cube without the step's dimension: there
    the name is another dimension's element, nor a quoted text compared as a string (@<). A name
    in a set ({…}) of an area that also names what stays counts as a formula.

    shortcut: an area broken inside its brackets counts as a formula, and so does a name in a
    formula that another dimension also has; such a warning may be one too many."""
    areas, formulas, lines, dims = set(), set(), {}, {}
    deleted = {text.key(n) for n in said}
    for n, hits in said.items():
        kn = text.key(n)
        for p, no in hits:
            if not p.lower().endswith('.rux') or os.path.basename(p).lower() == own:
                continue
            ls = lines.get(p) or lines.setdefault(p, text._read(p).split('\n'))
            line = ls[no - 1]
            if line.lstrip().startswith('#'):
                continue
            at = [(a, b) for a, b, t in text._names(line) if text.key(t) == kn]
            if at and all(STRING_BEFORE.search(line[:a - 1]) or STRING_AFTER.match(line[b + 1:]) for a, b in at):
                continue  # a string compared with @< and the like ('2023-12'), no element
            area = re.match(r'\s*(\[[^\]]*\])\s*(?:=|$)', line.rstrip())  # `=` or `=>` may follow on the next line
            feeder = any(x.strip().upper().startswith('FEEDERS') for x in ls[:no - 1])
            inside = area and any(text.key(t) == kn for _, _, t in text._names(area.group(1)))
            if inside and dimension:
                c = p[:-4] + '.cub'
                if c not in dims:
                    dims[c] = {d.split(':')[0] for d, _ in cub.read_dims(c)} if os.path.isfile(c) else None
                if dims[c] is not None and dimension not in dims[c]:
                    continue
            # a set in the area that also names elements that stay: the server skips the whole statement, so they lose it too
            kept_too = False
            for x in re.findall(r'\{([^}]*)\}', area.group(1)) if inside else ():
                ks = {text.key(t) for _, _, t in text._names(x)}
                kept_too = kept_too or kn in ks and not ks <= deleted
            (areas if (feeder or inside) and not kept_too else formulas).add(f'{os.path.basename(p)} ({n})')
    return sorted(areas), sorted(formulas)


def _rule_warnings(i, said, own='', dimension=None):
    """lint's warnings for the rules that name what a forced step deletes, formulas first."""
    areas, formulas = _rules(said, own, dimension)
    return [(i, 'warning', f'{len(r)} {what}: {", ".join(r[:10])}') for r, what in ((formulas, RULES_NAME), (areas, RULE_AREAS)) if r]


def _named(src, i, step, s, earlier, removed):
    """lint's check of what a deleting step refuses without force, and with force of the
    rules the server would stop at. Names in a dimension changed by an earlier step are
    not checked here; the run checks them when it gets there. Places in removed, which
    earlier steps delete, do not count."""
    files, below = set(removed), tuple(r + os.sep for r in removed)

    def left(said):
        return {n: rest for n, hits in said.items() if (rest := [h for h in hits if h[0] not in files and not h[0].startswith(below)])}
    if step in ('rename_elements', 'anonymize_elements'):
        if s['dimension'] in earlier:
            return []
        names = list(s.get('mapping') or {}) if step == 'rename_elements' else matching(src, s['dimension'], s['match'], leaves=False) if 'match' in s else s.get('names') or []
        out = []
        if step == 'anonymize_elements':
            try:
                model._numbering(names, s['pattern'], None)
            except ValueError as e:
                out.append((i, 'error', str(e)))
            except (KeyError, IndexError) as e:
                return [(i, 'error', f'pattern {s["pattern"]!r}: {e!r}')]
        said = left(text.references(src, names))  # the text files first: few names are in them, every other dimension is read for those only
        shared = model._other_owners(src, s['dimension'], list(said)) if said else {}
        said = {n: h for n, h in said.items() if n in shared}
        if said:  # as rename_elements refuses: a quoted name in a rule does not say which dimension it means
            out.append((i, 'error', f'mentioned in text files and present in other dimensions {sorted({d for n in said for d in shared[n]})[:5]}: {model.places(src, said)}'))
        return out
    if step == 'delete_cube':
        said = model._cube_mentions(src, s['cube'])[2]
    elif step in ('delete_elements', 'keep_elements') and s['dimension'] not in earlier:
        names = matching(src, s['dimension'], s['match'], leaves=False) if 'match' in s else model.year_names(src, s['dimension'], s['year']) if 'year' in s else s.get('names') or []
        if step == 'keep_elements':
            if not names:
                return []
            names = model.keep_gone(src, s['dimension'], names)
        said = text.references(src, names)
    elif step == 'delete_clients' and '}Clients' not in earlier:
        keep = {text.key(k) for k in s.get('keep', model.KEEP)}
        said = text.references(src, [n for n in model.users(src) if text.key(n) not in keep])
    else:
        return []
    said = left(said)
    if not said:
        return []
    if not s.get('force'):
        way = 'put them in keep or set force' if step == 'delete_clients' else 'set force to delete anyway'
        return [(i, 'error', f'mentioned in text files, {way}: {model.places(src, said)}')]
    return _rule_warnings(i, said, dimension='}Clients' if step == 'delete_clients' else s.get('dimension'))


def _rename(a, b, tries=5):
    """os.rename, tried again after a pause on PermissionError: on Windows a virus scanner
    or the indexer may hold a freshly written folder for a moment (2 of 5 test runs)."""
    for t in range(tries):
        try:
            return os.rename(a, b)
        except PermissionError:
            if t == tries - 1:
                raise
            time.sleep(0.2 * 2 ** t)


def run(spec, replace=False, log=print):
    """Copy source to target and apply the steps. Returns the target."""
    check(spec)
    found = lint(spec)
    errors = [f'step {i}: {t}' for i, kind, t in found if kind == 'error']
    if errors:
        raise ValueError('run file not run, nothing copied:\n' + '\n'.join(errors))
    for i, _, t in found:
        log(f'warning: {where(i)}: {t}')
    src, dst = os.path.abspath(spec['source']), os.path.abspath(spec['target'])
    if not os.path.exists(dst) and os.path.exists(os.path.join(dst + '.old', MARKER)):
        os.rename(dst + '.old', dst)  # a failed swap that could not be undone left the last good copy there
        log(f'put back {dst} from {dst}.old')
    replacing = os.path.exists(dst) and bool(os.listdir(dst))  # an empty folder holds nothing to lose
    if replacing:
        if not os.path.exists(os.path.join(dst, MARKER)):
            raise ValueError(f'target exists and was not made by a run, not touching it: {dst}')
        if not replace:
            raise ValueError(f'target exists, replace it with --replace: {dst}')
        if busy := _listening(spec):
            raise ValueError(f'a server answers on port {", ".join(busy)} of the target, stop it before replacing {dst}')
    marks = _read(os.path.join(dst, MARKER)) if replacing else b''
    if 'cfg' in spec and os.path.exists(_cfg_paths(spec)[1]) and CFG_OURS not in marks:
        raise ValueError(f'{_cfg_paths(spec)[1]} exists and was not made by a run (or by one of an older version), not touching it: move it away')
    # build next to the target and swap at the end: a failed step keeps the last good copy
    work, old = dst + '.partial', dst + '.old'
    for p in (work, old):
        if os.path.exists(p) and not os.path.exists(os.path.join(p, MARKER)):
            raise ValueError(f'{p} exists and was not made by a run, not touching it')
    if os.path.exists(work):
        shutil.rmtree(work)
    os.makedirs(work)
    log_ours = LOG_OURS in marks
    with open(os.path.join(work, MARKER), 'wb') as f:  # before copying: an interrupted copy stays ours to remove
        f.write(f'made from {src}\n'.encode('utf-8') + (LOG_OURS if log_ours else b'') + (CFG_OURS if 'cfg' in spec or CFG_OURS in marks else b''))
    # a running server keeps its newest transaction log locked; a dev copy needs none of them.
    # Stored feeders are copied with the file times: the server checks them against those times.
    # A source made by a run has its own marker, which would replace the one just written
    skipped = compare.model_copies(src)
    meter, total, copied = _Meter(log), _size(src, skipped), 0

    def copy(s, d):
        nonlocal copied
        _copy_with_time(s, d)
        copied += os.path.getsize(d)
        meter('copying the source', copied, total)
    shutil.copytree(src, work, copy_function=copy, dirs_exist_ok=True,
                    ignore=lambda d, names: [n for n in names if compare.derived(n) and not n.lower().endswith('.feeders')
                                             or (n == MARKER or n in skipped) and os.path.samefile(d, src)])
    for folder, _, _ in os.walk(work):  # the source may be a read-only copy
        os.chmod(folder, 0o755)
    log(f'copied {src}: {_size(work) / 1e6:.1f} MB')
    if skipped:
        log(f'not copied, copies of a model that the server does not load: {", ".join(skipped)}')
    log(f'chores set inactive: {", ".join(deactivate_chores(work)) or "none were active"}')
    groups = missing_groups(work)
    if groups:
        log(f'}}Groups.dim missing, written with the {len(groups)} groups the cubes name: {", ".join(groups)}')
    gone = []  # element names that deleting or renaming should have removed everywhere
    many = []  # model.Gone of keep_elements steps above model.MANY names, searched alongside
    moved = []  # renamed names of gone, the only ones searched in workbooks
    renamed = set()  # dimensions whose element names or text attributes changed, or that lost elements
    publish = {}  # files beside the target: {path: the new one, waiting for the swap}
    pending, held, held_gones = set(), set(), []  # dim_only: cubes the server shrinks at its next save, and the names they still hold
    cub.progress = meter  # cleared before the residue search, whose workers would inherit it
    try:
        for i, s in enumerate(spec.get('steps', []), 1):
            log(f'starting step {i} {s["step"]}')  # a step on a large model can run for an hour; 'step i' lines count finished steps
            args = {k: v for k, v in s.items() if k != 'step'}
            first, dropped = len(gone), None
            if 'match' in args:
                args['names'] = matching(work, args['dimension'], args.pop('match'), leaves=False)
            if 'year' in args:  # what is named after that year now, so a later run also keeps new days of it
                args['names'] = model.year_names(work, args['dimension'], args.pop('year'))
            if ('match' in s or 'year' in s) and not args['names'] and args['dimension'] in renamed:  # lint warns of the others; it cannot check after an earlier step changed the dimension
                log(f'warning: step {i}: {"pattern " + s["match"] if "match" in s else "year " + str(s["year"])} matches nothing in {s["dimension"]} at this point')
            if s['step'] == 'keep_elements':  # what goes is everything else
                dropped = model.keep_gone(work, args['dimension'], args['names'])
                if isinstance(dropped, model.Gone):
                    many.append(dropped)
                else:
                    gone += dropped
            else:
                gone += args.get('names', []) + list(args.get('mapping', {})) + ([args['cube']] if s['step'] == 'delete_cube' else [])
            if s['step'] == 'delete_clients':
                keep = {text.key(k) for k in args.get('keep', model.KEEP)}
                gone += [n for n in model.users(work) if text.key(n) not in keep]
            if s['step'] in ('rename_elements', 'anonymize_elements', 'anonymize_attribute', 'delete_elements', 'keep_elements'):
                renamed.add(args['dimension'])
            if s['step'] == 'delete_clients':
                renamed |= {'}Clients', '}PerfClients'}
            if s['step'] in ('rename_elements', 'anonymize_elements'):
                moved += gone[first:]
            if args.get('force'):
                # at start the server skips a rule statement that names an element or cube it does not know (as a program it waits in a window `TM1 Error` first)
                own = (args.get('cube', '') + '.rux').lower()
                said = text.references(work, dropped) if isinstance(dropped, model.Gone) else text.references(work, gone[first:])
                for warning in _rule_warnings(i, said, own, '}Clients' if s['step'] == 'delete_clients' else args.get('dimension')):
                    if warning not in found:  # lint said it before the copy
                        log(f'warning: step {i}: {warning[2]}')
            if s['step'] == 'keep_elements':  # what goes is known already
                result = model.delete_elements(work, args['dimension'], dropped, args.get('force', False), args.get('dim_only', False)) if dropped else []
            else:
                result = getattr(model, s['step'])(work, **args)
            if args.get('dim_only') and (dropped or args.get('names')):
                pending.update(os.path.basename(p)[:-4] for p in model._cubes_with(work, args['dimension']))
                if isinstance(dropped, model.Gone):
                    held_gones.append(dropped)
                else:
                    held.update(text.key(n) for n in (dropped if dropped is not None else args['names']))
            if s['step'] == 'delete_clients':
                users = {text.key(n) for n in model.users(work)}
                other = sorted(f for f in os.listdir(work) if '}' not in f and text.key(f) not in users and os.path.isdir(os.path.join(work, f)))
                if other:
                    log(f'warning: {len(other)} folders that are no user\'s stay as they are, check their names and content: {", ".join(other[:10])}')
            log(f'step {i} {s["step"]}: ' + ('all cells, not counted' if result is None else f'{result} cells' if isinstance(result, int) else f'{len(result)} files'))
        pending = sorted(c for c in pending if os.path.isfile(os.path.join(work, c + '.cub')))  # a later step may delete one
        if pending:
            log(f'{len(pending)} cubes keep the cells of elements deleted with dim_only in their files: the server does not '
                f'load them, so in memory the cubes are small at once; a file shrinks when the server saves that cube after a change: '
                f'{", ".join(pending[:10])}' + (' ...' if len(pending) > 10 else ''))
        # paths and cfg before the swap: a failure here also keeps the last good copy
        paths = {o.rstrip('\\/'): n.rstrip('\\/') for o, n in spec.get('paths', {}).items()}
        watch = set(paths)
        if 'cfg' in spec:
            cfg_src, cfg_dst = _cfg_paths(spec)
            raw = _cfg_source(cfg_src)
            settings = {'StartupChores': None, **spec['cfg']}
            _stage(publish, cfg_dst, configure(raw, settings))
            root = cfg_values(raw).get('databasedirectory', '').rstrip('\\/').rsplit('\\', 1)[0]
            low = {k.lower(): v for k, v in spec['cfg'].items()}
            new = str(low['databasedirectory']).rstrip('\\/').rsplit('\\', 1)[0]
            if not os.path.isfile(cfg_src):
                log(f'no tm1s.cfg beside the source: wrote {cfg_dst} from cfg alone, paths in processes not checked')
            elif not (WINDOWS_ABSOLUTE.match(root) and WINDOWS_ABSOLUTE.match(new)):
                # a relative folder such as '.' would match all over the TI code
                log(f'warning: paths in processes not checked, DataBaseDirectory is not an absolute Windows path: {root!r}, {new!r}')
            else:
                if spec.get('rewrite_paths'):
                    paths = {root: new, **paths}
                watch.add(root)
        if paths:
            done = rewrite_paths(work, paths)
            log(f'paths: {", ".join(f"{o} -> {n}" for o, n in paths.items())} in {sum(done.values())} places of {len(done)} files')
        if 'cfg' in spec:
            # the server's log settings sit beside tm1s.cfg; a file appender may name the source folder
            props = [os.path.join(os.path.dirname(p), 'tm1s-log.properties') for p in (cfg_src, cfg_dst)]
            if os.path.exists(props[0]) and os.path.exists(props[1]) and not log_ours:
                log(f'kept {props[1]}: not written by a run; delete it to get the source\'s')
            elif os.path.exists(props[0]):
                raw = _read(props[0])
                if paths:  # Java properties also spell a path with doubled backslashes or slashes
                    spelled = {f(o).lower(): f(n) for o, n in paths.items() for f in SPELLINGS}
                    raw = _path_rx(*spelled).sub(lambda m: spelled[m.group(1).decode('utf-8').lower()].encode('utf-8'), raw)
                _stage(publish, props[1], raw)
                if not log_ours:
                    with open(os.path.join(work, MARKER), 'ab') as f:
                        f.write(LOG_OURS)
                if watch and _path_rx(*{f(o) for o in watch for f in SPELLINGS}).search(raw):
                    log(f'warning: {props[1]} names a source folder, check its log files before starting the server')
        # processes and control cubes with fixed paths into the source would read or write production files
        for folder in sorted(watch):
            rx = _path_rx(folder)
            hits = [n for n in sorted(os.listdir(work)) if n.lower().endswith(('.pro', '.cub')) and _names_folder(os.path.join(work, n), rx, [folder])]
            if hits:
                log(f'warning: {len(hits)} processes or cubes name the source folder {folder}: {", ".join(hits)}')
        # data sources keep DSN, user and password: run by hand, such a process reaches the production database
        odbc = [n[:-4] for n in sorted(os.listdir(work)) if n.lower().endswith('.pro') and ODBC.search(_read(os.path.join(work, n)))]
        if odbc:
            log(f'warning: {len(odbc)} processes use ODBC, check their data sources before running them: {", ".join(odbc)}')
        if not any(s['step'] == 'delete_clients' for s in spec.get('steps', [])):
            log('warning: no delete_clients step, all users stay with their names, production passwords and private folders')
        stale = _stale_feeders(work, renamed)
        if stale:
            log(f'stored feeders removed: {", ".join(stale[:5])}{" and more" if len(stale) > 5 else ""} hold renamed or deleted elements; the server rebuilds all of them at start')
            model.remove_feeders(work)
        log(f'file times of the source given back to {_source_times(src, work)} changed files' + ('' if stale else ', so stored feeders stay valid'))
    except BaseException:
        shutil.rmtree(work)
        for tmp in publish.values():
            os.remove(tmp)
        raise
    finally:
        cub.progress = None
    # swap by renaming: a failing delete of the old copy can no longer damage the new one.
    # The old copy and the old settings go only when all of the new is in place
    if os.path.exists(old):
        shutil.rmtree(old)
    before = {p: _read(p) if os.path.exists(p) else None for p in publish}
    undo = []  # what was done, newest last: undone by that, not by what is on disk
    try:
        if os.path.exists(dst):
            _rename(dst, old)
            undo.append(lambda: os.rename(old, dst))
        _rename(work, dst)
        undo.append(lambda: os.rename(dst, work))
        for p, tmp in publish.items():
            os.replace(tmp, p)
            undo.append(lambda p=p: os.remove(p) if before[p] is None else _write(p, before[p]))
    except BaseException:
        for back in undo[::-1] + [lambda tmp=tmp: os.remove(tmp) for tmp in publish.values() if os.path.exists(tmp)]:
            try:  # each on its own: one that fails must not skip the rest
                back()
            except OSError as e:
                log(f'warning: could not undo a part of the failed swap: {e!r}')
        shutil.rmtree(work, ignore_errors=True)  # as after a failed step
        if os.path.exists(old):
            log(f'warning: the last good copy stays in {old}')
        raise
    shutil.rmtree(old, ignore_errors=True)
    if 'cfg' in spec:
        log(f'wrote {cfg_dst}: ' + ', '.join(f'{k}={v}' for k, v in settings.items()))
        if props[1] in publish:
            log(f'copied {props[0]}')
        # the server does not create its log folder; only beside the target, elsewhere it is not ours to write
        logs = str(low['loggingdirectory'])
        try:  # after the swap: a failure here must not end a finished run
            if os.path.isabs(logs) and _same(os.path.dirname(logs.rstrip('\\/')), os.path.dirname(dst)) and not os.path.isdir(logs):
                os.mkdir(logs)
                log(f'created LoggingDirectory {logs}')
        except OSError as e:
            log(f'could not create LoggingDirectory {logs}: {e}')
        if not os.path.isabs(logs):  # a Windows path seen from WSL
            log(f'LoggingDirectory {logs} not checked from here: it must exist before starting the server')
        elif not os.path.isdir(logs):
            log(f'create LoggingDirectory {logs} before starting the server')
    if gone or many:
        try:
            left = model.residues(dst, gone, many, zipped=moved)
        except Exception as e:  # the search only reports; the target is already complete
            log(f'warning: residue search failed: {e!r}')
            left = None
        if left is not None and pending:  # dim_only names stay in their cubes until the server saves them
            waiting = {c + '.cub' for c in pending}

            def held_name(n):
                return text.key(n) in held or any(text.key(n) in g for g in held_gones)
            left = {n: fs for n, fs in ((n, [f for f in fs if not (f in waiting and held_name(n))]) for n, fs in left.items()) if fs}
        if left:  # a name another dimension still has is that dimension's element: counted apart, not listed
            other = _elements_elsewhere(dst, left)
            left = {n: fs for n, fs in left.items() if n not in other}
            by = {}
            for ds in other.values():
                for d in set(ds):
                    by[d] = by.get(d, 0) + 1
            if other:
                log(f'{len(other)} removed names are still elements of other dimensions, not counted as residues: ' + ', '.join(f'{d} {k}' for d, k in sorted(by.items(), key=lambda x: -x[1])[:10]))
        if left is not None:
            log(f'residues: {len(left)} of {len(set(gone)) + sum(map(len, many))} removed names still in files' + _residue_lines(left))
    log(f'done: {dst}, {_size(dst) / 1e6:.1f} MB')
    return dst
