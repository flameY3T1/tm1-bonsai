"""Changes that span several files of a TM1 data directory.

An element lives in the `.dim`, in the hierarchy files below `<dimension>}hiers/`,
in the element table of every cube that uses the dimension, and by name in rules,
processes and views. The server maps cube data by element name, so the functions
here find entries by name. Elements of other hierarchies appear in cubes as
`Hierarchy<TAB>Element`; they are matched by the part after the TAB.

shortcut: binary files match names exactly, TM1 itself ignores case and spaces.
Upgrade when a model stores the same element in different spellings.
"""
import bisect
import copy
import glob
import os
from array import array
import re
import shutil
import struct

from . import cub, dim, text

BACKUP = re.compile(r'\.\d{14}(\.\d+)?$')


def _stream(path, plan):
    """[path] if cub.rewrite changed the cube file, else []. Memory does not grow with the cube."""
    return [path] if cub.rewrite(path, plan) else []


def _pieces(path, overlap=4096, start=0, end=None):
    """The file from `start` (up to `end`) in 8 MB pieces that overlap by `overlap` bytes
    (longer than any name or path): address space does not depend on the file size."""
    with open(path, 'rb') as f:
        f.seek(start)
        prev, left = b'', (1 << 62) if end is None else end - start
        while left > 0 and (piece := f.read(min(8 << 20, left))):
            left -= len(piece)
            buf = prev + piece
            yield buf
            prev = buf[-overlap:]


def _lower(b, ascii_only):
    """Bytes lowered as str.lower does: bytes.lower lowers only ASCII, enough while all names are ASCII."""
    return b.lower() if ascii_only else b.decode('utf-8', 'surrogateescape').lower().encode('utf-8', 'surrogateescape')


def _key_bytes(b, ascii_only):
    """Bytes as text.key compares names: lowered, without spaces."""
    return _lower(b, ascii_only).replace(b' ', b'')


MANY = 2000  # more names than this are not searched one by one in bytes (as text._any_of)
FEW = 32  # _mentions searches up to this many names in bytes, above it says yes (as dim.has)


def _mentions(path, names, start=0, end=None):
    """Whether any of the names occurs in the file from `start` (up to `end`), ignoring case and spaces: a cheap test before a rewrite."""
    # lowered pieces and plain substring tests: a case-insensitive alternation reads only about 20 MB/s
    if len(names) > FEW:  # a substring test per name and piece costs more than the exact pass that follows anyway
        return True
    low = [text.key(n).encode('utf-8', 'surrogateescape') for n in names]
    ascii_only = all(n.isascii() for n in low)
    return any(any(n in buf for n in low) for buf in (_key_bytes(b, ascii_only) for b in _pieces(path, start=start, end=end)))


def _rewrite(path, change):
    d = dim.load(path)
    if change(d):
        with open(path, 'wb') as f:
            f.write(dim.write(d))
        return [path]
    return []


def _dim_files(data, dimension):
    return [os.path.join(data, dimension + '.dim')] + sorted(glob.glob(os.path.join(glob.escape(data), glob.escape(dimension) + '}hiers', '*.dim')))


def _cube_files(data):
    return sorted(glob.glob(os.path.join(glob.escape(data), '*.cub')))


def cubes_without_dimension(data):
    """{cube: [dimensions it needs that have no .dim]}: broken in the source (a dimension
    deleted by hand). The server logs an error at start and leaves the cube out; its names
    still count as residues. Control dimensions (}Cubes and the like) are no files."""
    have, out = _dim_names(data), {}
    for p in _cube_files(data):
        try:
            lost = _missing_dims(p, have)
        except (ValueError, IndexError, struct.error, OSError):  # an unreadable cube is no step's business here: the step on it reports it
            continue
        if lost:
            out[os.path.basename(p)[:-4]] = lost
    return out


def _dim_names(data):
    return {os.path.basename(p)[:-4].casefold() for p in glob.glob(os.path.join(glob.escape(data), '*.dim'))}


def _missing_dims(cube_path, have):
    return [d for d, _ in cub.read_dims(cube_path) if not d.startswith('}') and d.casefold() not in have]


def _cubes_with(data, dimension):
    """Cube files that use the dimension, found from their first bytes only."""
    return [p for p in _cube_files(data) if any(d == dimension for d, _ in cub.read_dims(p))]


def _plain(name):
    return name.rsplit('\t', 1)[-1]


def _at(c, *dimensions):
    """Positions of the dimensions in the cube file: a cube whose dimensions were
    reordered stores them, their tables and its coordinates in that order."""
    names = [d for d, _ in c.dims]
    return [names.index(d) for d in dimensions]


def _require(dimension, names, known):
    missing = sorted(set(names) - known)
    if missing:
        raise KeyError(f'not in {dimension}: {missing[:5]}')


def _check_known(data, dimension, names):
    """KeyError for names that are no element of the dimension or its hierarchies."""
    left = set(names)
    for p in _dim_files(data, dimension):
        left -= dim.has(p, left)
    _require(dimension, names, set(names) - left)


def _keyed(path, names):
    """[(element name, its text.key)] of the .dim whose key equals that of one of the names.
    A byte search first: most files of a large model do not name them at all."""
    if not names or not _mentions(path, names):
        return []
    wanted = {text.key(n) for n in names}
    return [(e, k) for e, _, _ in dim.entries(path) for k in [text.key(e)] if k in wanted]


def _other_owners(data, dimension, names):
    """{name: [other dimensions that also have an element of that name]}; for a Gone
    the keys are text.key of the names."""
    many = isinstance(names, Gone)
    wanted = None if many else {text.key(n): n for n in names}
    out = {}
    for p in sorted(glob.glob(os.path.join(glob.escape(data), '*.dim'))):
        other = os.path.basename(p)[:-4]
        if other == dimension or other.startswith('}'):  # control dimensions hold line numbers and the like
            continue
        if many:
            for k in {k for e, _, _ in dim.entries(p) for k in [text.key(e)] if k in names}:
                out.setdefault(k, []).append(other)
            continue
        for _, k in _keyed(p, names):
            out.setdefault(wanted[k], []).append(other)
    return out


def rename_elements(data, dimension, mapping):
    """Rename elements ({old: new}) in dimension, hierarchies, cubes and text files.

    Returns the changed files. Refuses names that rules, processes or views mention
    and that also exist in another dimension, because a quoted name in a rule does
    not say which dimension it means.
    """
    _check_known(data, dimension, mapping)
    key = text.key
    staying = {k for p in _dim_files(data, dimension) for e, k in _keyed(p, list(mapping.values())) if e not in mapping}
    clash = sorted(n for n in mapping.values() if key(n) in staying)
    if clash or len({key(n) for n in mapping.values()}) != len(mapping):
        raise ValueError(f'new names collide in {dimension}: {clash[:5]}')
    mentioned = text.references(data, mapping)
    shared = _other_owners(data, dimension, mapping)
    unclear = {n: shared[n] for n in mentioned if n in shared}
    if unclear:
        raise ValueError(f'mentioned in text files and present in other dimensions: {dict(list(unclear.items())[:5])}')

    # the rename history of the second .dim layout names elements too: dim.rewrite follows it
    changed = [f for f in _dim_files(data, dimension) if dim.rewrite(f, mapping)]
    changed += [f for f in _cubes_with(data, dimension) if cub.edit_table(f, dimension, rename=mapping)]  # cells copied as bytes
    clear = {o: n for o, n in mapping.items() if o not in shared}
    changed += _rename_attribute_values(data, clear)
    changed += list(text.rename_in_zips(data, clear))
    changed += list(text.follow_lists(data, dimension, mapping))
    return changed + list(text.rename(data, {n: mapping[n] for n in mentioned}))


def _rename_attribute_values(data, mapping):
    """Text attribute values that name a renamed element (`Gross_Account` = '1800'), in
    every dimension. Only for names no other dimension has, so the value is clear.
    A new name None deletes the cell.

    shortcut: any text cell equal to an old name counts, also free text such as a
    comment that reads '2024'. Upgrade to a list of attributes when a model shows more.
    """
    wanted = mapping if isinstance(mapping, Gone) else {text.key(o): n for o, n in mapping.items()}

    def cell(co, v):
        if isinstance(v, str) and text.key(v) in wanted:
            return None if wanted[text.key(v)] is None else (co, wanted[text.key(v)])
        return co, v

    if not wanted:
        return []
    changed = []
    for f in _cube_files(data):
        # a scan of the cells first: rewriting a cube costs about twice as much, and most hold no such value
        if os.path.basename(f).startswith('}ElementAttributes_') and _mentions(f, mapping) and \
                any(isinstance(v, str) and text.key(v) in wanted for _, v in cub.cells(f)):
            cub.rewrite_cells(f, cell)
            changed.append(f)
    return changed


def attributes(data, dimension):
    """{attribute: type} of a dimension: 'a' alias, 's' text, 'n' number (the .dim stores a, g, r)."""
    p = os.path.join(data, '}ElementAttributes_' + dimension + '.dim')
    if not os.path.exists(p):
        return {}
    return {e.name: {'a': 'a', 'g': 's', 'r': 'n'}.get(e.type, e.type) for e in dim.load(p).elements}


def _numbering(order, pattern, seed):
    """{old: new} with n counted from 1 in the given order, or, with a seed, in an
    order mixed by seed and name: the number then tells nothing about the position."""
    import hashlib

    if seed is not None:
        order = sorted(order, key=lambda n: hashlib.blake2b(f'{seed}\0{n}'.encode('utf-8', 'surrogateescape'), digest_size=8).digest())
    mapping = {old: pattern.format(n=i) for i, old in enumerate(order, 1)}
    if len(set(mapping.values())) < len(mapping):
        raise ValueError(f'pattern {pattern!r} gives the same name twice, it needs {{n}}')
    return mapping


def anonymize_elements(data, dimension, names, pattern, attributes=None, seed=None):
    """Rename elements by a pattern and overwrite their stored text attributes.

    `pattern` is a Python format string with n, counted from 1 in .dim order, so the
    same elements get the same names on every run: 'CUSTOMER_{n:04d}'. With `seed` the
    numbers follow an order mixed by seed instead, the same on every run. `attributes`
    maps attribute names to such a pattern, which may also use {name}, the new
    element name. Default: every alias gets the new name. Only stored values change;
    numeric attributes are refused. Returns the changed files.
    """
    names = set(names)
    order = [n for n, _, _ in dim.entries(os.path.join(data, dimension + '.dim')) if n in names]
    if len(order) < len(names):
        raise KeyError(f'not in the main hierarchy of {dimension}: {sorted(names - set(order))[:5]}')
    return _anonymize(data, dimension, _numbering(order, pattern, seed), attributes)


def _anonymize(data, dimension, mapping, attrs):
    kinds = attributes(data, dimension)  # the module function, shadowed by the parameter above
    if attrs is None:
        attrs = {a: '{name}' for a, t in kinds.items() if t == 'a'}
    unknown = sorted(set(attrs) - set(kinds))
    if unknown:
        raise KeyError(f'no such attributes of {dimension}: {unknown}')
    numeric = sorted(a for a in attrs if kinds[a] == 'n')
    if numeric:
        raise ValueError(f'numeric attributes cannot take a name: {numeric}')
    number = {new: i for i, new in enumerate(mapping.values(), 1)}
    changed = rename_elements(data, dimension, mapping)

    p = os.path.join(data, '}ElementAttributes_' + dimension + '.cub')
    if not attrs or not os.path.exists(p):
        return changed
    stored = [d for d, _ in cub.read_dims(p)]
    je, ja = stored.index(dimension), stored.index('}ElementAttributes_' + dimension)
    el, at = {}, {}  # index -> name, of the renamed elements and the chosen attributes only: the table may hold millions

    def visit(t, n, i):
        if t == je and _plain(n) in number:
            el[i] = _plain(n)
        elif t == ja and n in attrs:
            at[i] = n
    cub.table_names(p, visit)

    def cell(co, v):
        e, a = el.get(co[je]), at.get(co[ja])
        return (co, attrs[a].format(n=number[e], name=e)) if isinstance(v, str) and e is not None and a is not None else (co, v)
    cub.rewrite_cells(p, cell)
    return changed + [p]


class Gone:
    """The elements of a dimension that keep_elements deletes, picked by position in the
    .dim, for millions of names: a membership test by 64-bit hashes of the exact name
    (binary files, `name`) and of text.key (text files, `in`), about 90 bytes per name
    instead of a few hundred for the names themselves in sets and dicts. As a mapping it reads
    like {key: None}, what deleting means to follow_lists and the attribute values.

    shortcut: a kept name whose 64-bit hash equals a deleted one's counts as deleted,
    a chance of about the number of names in 2**64 per test.
    """

    def __init__(self, path, keep):
        exact, keyed, odd, self.ascii = array('q'), array('q'), [], True
        for i, (n, _, _) in enumerate(dim.entries(path)):
            if not keep[i]:
                exact.append(hash(n.encode('utf-8', 'surrogateescape')))
                k = text.key(n)
                keyed.append(hash(k))
                self.ascii = self.ascii and k.isascii()
                if len(odd) <= MANY and not re.fullmatch(r'[A-Za-z0-9_]+', k):
                    odd.append(k)
        # names that are not one word token: the residue search needs them by name
        self.odd = odd if len(odd) <= MANY else []
        # exact: a set, tested once per entry of every file and table (about 75 bytes a name);
        # keyed: a sorted array (16 bytes), tested only on tokens of text files and text cells
        self.exact, self.keyed = frozenset(exact), array('q', sorted(keyed))
        self.excluded = frozenset()

    def name(self, nb):
        """Whether the exact name bytes are one of the deleted names."""
        return hash(nb) in self.exact

    def __contains__(self, k):  # k: text.key of a name
        h = hash(k)
        i = bisect.bisect_left(self.keyed, h)
        return k not in self.excluded and i < len(self.keyed) and self.keyed[i] == h

    def get(self, k, default=None):
        return None if k in self else default

    def __getitem__(self, k):
        if k in self:
            return None
        raise KeyError(k)

    def __len__(self):
        return len(self.exact)

    def without(self, keys):
        """The same names except those whose text.key is in keys."""
        out = copy.copy(self)
        out.excluded = self.excluded | frozenset(keys)
        return out


def delete_elements(data, dimension, names, force=False, dim_only=False):
    """Delete elements and all cells stored on them. Returns the changed files.

    Cubes end up the way the server writes them after such a deletion: entries and
    cells gone, higher indexes moved down, element count reduced. Refuses elements
    that rules, processes or views mention, unless force is set. names may be a Gone.

    dim_only leaves the cubes as they are: the server does not load cells of elements
    its dimension lacks, so in memory the cube is small at once, and drops them from the
    cube's file when it next saves that cube after a change. Until then the files keep them.
    """
    many = isinstance(names, Gone)
    if not many:
        names = set(names)
        _check_known(data, dimension, names)
    mentioned = text.references(data, names)
    if mentioned and not force:
        raise ValueError(f'mentioned in text files, set force to delete them anyway: {places(data, mentioned)}')

    test = names.name if many else names
    changed = [f for f in _dim_files(data, dimension) if dim.rewrite(f, gone=test)]
    if not dim_only:
        changed += [f for f in _cubes_with(data, dimension) if cub.edit_table(f, dimension, gone=test)]
    # text attributes that point to a deleted element (`Region` = 'KR_DE_DIREKT') lose the value
    shared = _other_owners(data, dimension, names)
    changed += list(text.follow_lists(data, dimension, names if many else dict.fromkeys(names)))
    return changed + _rename_attribute_values(data, names.without(shared) if many else {n: None for n in names if n not in shared})


# a name that stands for a period: a year, with a short prefix (GJ2024, FY2024) and month, quarter,
# day or a suffix after it (2024-01, 2024-Q1, 20240101, 2024_Plan)
DATED = re.compile(r'[A-Za-z]{0,4}[-_ ]?((?:19|20)\d\d)(?:[-_./ ]?(?:Q[1-4]|H[12]|0\d|1[0-2])(?:[-_./ ]?(?:0[1-9]|[12]\d|3[01]))?)?(?:[-_ ].*)?', re.I)


def time_dimensions(data):
    """[{'dimension', 'elements', 'years': {year: elements}}] for every time dimension
    (_time_dimension): the only ones year_names takes a year for."""
    out = []
    for p in sorted(glob.glob(os.path.join(glob.escape(data), '*.dim'))):
        if not os.path.basename(p).startswith('}') and (t := _time_dimension(p)):
            out.append(t)
    return out


def _time_dimension(p):
    """Its entry of time_dimensions when at least half of its leaves are named after a period
    (DATED) of at least two years, else None. Leaves, not all elements: master data with a
    structure per year (S2024_…) or numbers that read as year and month (190405, an account
    2010) would lose real leaves with their cells. There the elements are picked by hand.
    shortcut: by name only."""
    years, n, leaves, dated = {}, 0, 0, 0
    for e, t, _ in dim.entries(p):
        n += 1
        leaves += t != 'c'
        if m := DATED.fullmatch(e):
            years[m.group(1)] = years.get(m.group(1), 0) + 1
            dated += t != 'c'
    if len(years) >= 2 and leaves and dated * 2 >= leaves:
        return {'dimension': os.path.basename(p)[:-4], 'elements': n, 'years': dict(sorted(years.items()))}
    return None


def year_names(data, dimension, year):
    """What keep_elements keeps for one year: every element named after a period of that year, and
    every leaf named after no period (measures such as Headcount). Consolidations named after no
    period stay only as parents of what stays, so a total over all years keeps no other year.
    Empty when nothing is named after that year: keeping only the undated leaves is no year.
    Month 00 (202200) is the year's own element, as some models name it. Refuses a dimension
    that is no time dimension (_time_dimension)."""
    path = os.path.join(data, dimension + '.dim')
    t = _time_dimension(path)
    if t is None:
        raise ValueError(f'{dimension} is no time dimension (fewer than half of its leaves are named after a period of at least two years): pick the elements to keep with names or match')
    if str(year) not in t['years']:
        return []
    return [e for e, t, _ in dim.entries(path) if (m := DATED.fullmatch(e)) and m.group(1) == str(year) or not m and t != 'c']


def kept(data, dimension, names):
    """The names, every element below them and every parent above any of these, in the
    main hierarchy: what keep_elements keeps."""
    path, keep = _kept_mask(data, dimension, names)
    return {n for i, (n, _, _) in enumerate(dim.entries(path)) if keep[i]}


def _kept_mask(data, dimension, names):
    path = os.path.join(data, dimension + '.dim')
    try:
        return path, dim.kept_mask(path, names)
    except KeyError:
        _require(dimension, names, dim.has(path, names))
        raise


def keep_elements(data, dimension, names, force=False, dim_only=False):
    """Delete every element of the main hierarchy except the names, what is below them
    and their parents (see kept). Elements that only other hierarchies own stay.
    Returns the changed files, as delete_elements."""
    gone = keep_gone(data, dimension, names)
    return delete_elements(data, dimension, gone, force, dim_only) if gone else []


def keep_gone(data, dimension, names):
    """What keep_elements deletes: a list of names, or a Gone above MANY of them."""
    if not names:  # a pattern or year that found nothing must not empty the dimension
        raise ValueError(f'nothing to keep in {dimension}: it would delete every element')
    path, keep = _kept_mask(data, dimension, names)
    if len(keep) - sum(keep) > MANY:
        return Gone(path, keep)
    return [n for i, (n, _, _) in enumerate(dim.entries(path)) if not keep[i]]


def _leaves_below(data, dimension, names):
    """The names plus every element below them, in the dimension and its hierarchies.

    Cells are stored on leaves only (and, in some cubes, on consolidations), so a
    filter on a consolidation such as a year has to cover its children too.
    """
    out = set(names)
    known = set()
    for p in _dim_files(data, dimension):
        els = dim.load(p).elements
        known.update(e.name for e in els)
        todo = [i for i, e in enumerate(els) if e.name in names]
        seen = set()  # per file: another hierarchy may hold other children under the same name
        while todo:
            i = todo.pop()
            if i not in seen:
                seen.add(i)
                out.add(els[i].name)
                todo += [k for k, _ in els[i].children]
    _require(dimension, names, known)
    return out


def _cell_filter(data, c, where):
    """Per dimension of cube c: set of allowed element indexes, or None for all."""
    allowed = [None] * len(c.dims)
    for dimension, wanted in (where or {}).items():
        (j,) = _at(c, dimension)
        names = _leaves_below(data, dimension, set(wanted))
        allowed[j] = {i for n, i in c.tables[j] if _plain(n) in names}
    return allowed


def delete_cells(data, cube, where=None):
    """Delete stored cells of a cube, all of them or those that `where` selects.

    `where` is {dimension: element names}; a consolidation stands for all
    elements below it. Element tables stay, as in the empty cubes the server
    writes. Returns the number of deleted cells, or None for a cube emptied
    without reading its cells (all cells, any size of cube).
    """
    path = os.path.join(data, cube + '.cub')
    if not where:
        c = cub.read_head(path)
        with open(path + '.tmp', 'wb') as f:
            f.write(cub.write(c))
        os.replace(path + '.tmp', path)
        return None
    checks = [(j, a) for j, a in enumerate(_cell_filter(data, cub.read_head(path), where)) if a is not None]
    if len(checks) == 1:  # the usual filter on one dimension: kept cells are copied as bytes
        ((j, a),) = checks
        return cub.drop_cells(path, j, a)
    count = 0

    def cell(co, v):
        nonlocal count
        if all(co[j] in a for j, a in checks):
            count += 1
            return None
        return co, v

    _stream(path, lambda c: cell)
    return count


COMPANIONS = ('}CellSecurity_', '}CellAnnotations_', '}CubeDrill_', '}LocalizedViewAttributes_', '}PickList_')
CONTROL = ('}Cubes', '}PerfCubes', '}Dimensions', '}Hierarchies')  # control dimensions that hold names of cubes and dimensions


CUBE_FILES = ('.cub', '.rux', '.feeders', '.vue', '}vues')
DIM_FILES = ('.dim', '}subs', '}hiers')


def _object_files(data, objects, suffixes=CUBE_FILES + DIM_FILES):
    """Files and folders below data that belong to the named cubes or dimensions."""
    own = {o.lower() + s for o in objects for s in suffixes}
    return [os.path.join(data, n) for n in sorted(os.listdir(data)) if n.lower() in own]


def _cube_mentions(data, cube):
    """The cube with its companions, their own files, and {cube: [(file, line number)]} outside them."""
    cubes = [cube] + [p + cube for p in COMPANIONS if os.path.isfile(os.path.join(data, p + cube + '.cub'))]
    own = _object_files(data, cubes, CUBE_FILES)  # a dimension of the same name goes only if unused
    return cubes, own, _mentioned_outside(data, [cube], own)


def places(data, mentioned, most=5):
    """{name: [(file, line number)]} as text: 'Admin: Load.pro line 12, ...; ...', at most `most` names."""
    def one(n, hits):
        return f'{n}: ' + ', '.join(f'{os.path.relpath(p, data)} line {no}' for p, no in hits[:3]) + (f' and {len(hits) - 3} more' if len(hits) > 3 else '')
    items = list(mentioned.items())
    return '; '.join(one(n, h) for n, h in items[:most]) + (f'; and {len(items) - most} more names' if len(items) > most else '')


def _mentioned_outside(data, names, own):
    """{name: [(file, line number)]} for names as whole words in rules, processes and views,
    without the files that go away with them. Whole words, not text.references: processes
    list cubes inside one string ('Sales,Price,')."""
    canon = {n.lower(): n for n in names}
    if not canon:
        return {}
    rx = re.compile(r'(?<![A-Za-z0-9_])(' + '|'.join(map(re.escape, canon)) + r')(?![A-Za-z0-9_])', re.I)
    skip = tuple(g + os.sep for g in own)
    hits = {}
    for p in text.files(data):
        if p in own or p.startswith(skip):
            continue
        for no, line in enumerate(text._read(p).split('\n'), 1):
            for m in rx.finditer(line):
                hits.setdefault(canon[m.group(1).lower()], []).append((p, no))
    return hits


def delete_cube(data, cube, force=False):
    """Delete a cube with its rules, views, feeders and companion cubes (cell security,
    annotations, drill, picklists), its entries in the control cubes, and the dimensions
    that no other cube uses (with their attributes, element security, subsets and
    hierarchies). Returns the removed and changed files.

    Refuses a cube that rules, processes or views of other objects mention, unless force
    is set; with force a rule that reads the cube fails when the server starts. A
    dimension that other text mentions stays, unless force is set or its .dim is gone
    already (then only its rest is left, which a mention cannot use). A control cube only when
    a dimension of it is missing (cubes_without_dimension), such as the attribute cube of a
    dimension deleted by hand: it goes with the rest of that dimension (subsets, hierarchies),
    also when text mentions that dimension.
    """
    path = os.path.join(data, cube + '.cub')
    if not os.path.isfile(path) or cube.startswith('}') and not _missing_dims(path, _dim_names(data)):
        raise KeyError(f'no such cube: {cube}')
    cubes, own, mentioned = _cube_mentions(data, cube)
    if mentioned and not force:
        raise ValueError(f'mentioned in text files, set force to delete it anyway: {places(data, mentioned)}')

    heads = {os.path.basename(p)[:-4]: cub.read_dims(p) for p in _cube_files(data)}
    candidates = [d for d, _ in heads[cube] if not d.startswith('}')]
    theirs = {p + d for d in candidates for p in ('}ElementAttributes_', '}ElementSecurity_')}
    used = {d for n, ds in heads.items() if n not in cubes and n not in theirs for d, _ in ds}
    dims = [d for d in candidates if d not in used]
    dim_objects = lambda ds: [o for d in ds for o in (d, '}ElementAttributes_' + d, '}ElementSecurity_' + d)]  # noqa: E731
    if not force:  # a dimension already without its .dim has nothing left a mention could need
        have = _dim_names(data)
        hit = _mentioned_outside(data, [d for d in dims if d.casefold() in have], own + _object_files(data, dim_objects(dims)))
        dims = [d for d in dims if d not in hit]
    removed = list(dict.fromkeys(own + _object_files(data, dim_objects(dims))))  # a control cube is its own and its dimension's
    for p in removed:
        shutil.rmtree(p) if os.path.isdir(p) else os.remove(p)

    # control cubes keep cubes and dimensions by name; their own objects carry prefixes
    # cube names leave }Cubes and }PerfCubes, dimension names }Dimensions and }Hierarchies:
    # a dimension of the same name as the cube may stay
    gone = lambda ext: {os.path.basename(p)[:-4].lower() for p in removed if p.lower().endswith(ext)}  # noqa: E731
    cube_names = gone('.cub')
    dim_names = gone('.dim') | {n.lower() for n in ['}Views_' + cube] + [p + d for d in dims for p in ('}Hierarchies_', '}Subsets_')]}
    names = {'}Cubes': cube_names, '}PerfCubes': cube_names, '}Dimensions': dim_names, '}Hierarchies': dim_names}
    prefixes = tuple(d.lower() + ':' for d in dims)  # hierarchies as Dimension:Hierarchy

    def plan(c):
        drop = []
        for j, ((dn, _), t) in enumerate(zip(c.dims, c.tables)):
            dead = {i for n, i in t if n.lower() in names[dn] or dn in ('}Dimensions', '}Hierarchies') and n.lower().startswith(prefixes)} if dn in CONTROL else set()
            if dead:
                c.tables[j] = [(n, i) for n, i in t if i not in dead]
                drop.append((j, dead))
        if not drop:
            return None
        return lambda co, v: None if any(co[j] in dead for j, dead in drop) else (co, v)

    def in_perf(d):  # the server rewrites }PerfCubes at start; remove the name for the residue search
        dead = {e.name for e in d.elements if e.name.lower() in cube_names}
        if dead:
            dim.delete_elements(d, dead)
        return bool(dead)

    perf = os.path.join(data, '}PerfCubes.dim')
    changed = _rewrite(perf, in_perf) if os.path.isfile(perf) else []
    return removed + changed + [p for f in glob.glob(os.path.join(glob.escape(data), '}*.cub')) for p in _stream(f, plan)]


def remaining(start, done, total):
    """', about 3 min left' from the share done since start (time.monotonic()), or '' before
    there is enough to go by. shortcut: assumes the rest goes as fast as what is done."""
    import time
    spent = time.monotonic() - start
    if done <= 0 or spent < 3 or done >= total:
        return ''
    left = spent * (total - done) / done
    return f', about {left:.0f} s left' if left < 90 else f', about {left / 60:.0f} min left'


def summary(data, log=lambda _: None):
    """Sizes of a data directory: {'cubes': [...], 'dimensions': [...]}, biggest cube first.

    Counts the cells of every cube in chunks (cub.count): memory does not depend on the cube.
    log(text) gets a line per cube and, in large cubes, at most one per second. Above PARALLEL
    bytes of cubes they are counted in WORKERS processes, largest first, a line per cube done.
    """
    import time

    files, last = _cube_files(data), time.monotonic()
    start = last
    sizes = {p: os.path.getsize(p) for p in files}
    total, done = sum(sizes.values()), 0
    counts = {}
    workers = min(os.cpu_count() or 1, WORKERS)
    if workers > 1 and sum(sizes.values()) > PARALLEL:
        import concurrent.futures
        with concurrent.futures.ProcessPoolExecutor(workers) as pool:
            todo = {pool.submit(cub.count, p): p for p in sorted(files, key=sizes.get, reverse=True)}
            for k, done in enumerate(concurrent.futures.as_completed(todo), 1):
                p = todo[done]
                counts[p] = done.result()
                done_bytes = sum(sizes[q] for q in counts)
                log(f'cube {k} of {len(files)}: {os.path.basename(p)[:-4]}, {sizes[p] / 1e6:,.0f} MB, {counts[p]:,} cells' + remaining(start, done_bytes, total))
    for k, p in enumerate(files if not counts else (), 1):
        head = f'cube {k} of {len(files)}: {os.path.basename(p)[:-4]}, {sizes[p] / 1e6:,.0f} MB'
        log(head + remaining(start, done, total))

        def tick(n):
            nonlocal last
            if time.monotonic() - last >= 1:
                last = time.monotonic()
                log(f'{head}, {n:,} cells counted' + remaining(start, done, total))
        counts[p] = cub.count(p, tick=tick)
        done += sizes[p]
    cubes = [{'name': os.path.basename(p)[:-4], 'bytes': sizes[p], 'cells': counts[p], 'dimensions': [d for d, _ in cub.read_dims(p)]} for p in files]
    log('dimensions')
    used = {}
    for c in cubes:
        for d in c['dimensions']:
            used.setdefault(d, []).append(c['name'])
    dims = []
    for p in sorted(glob.glob(os.path.join(glob.escape(data), '*.dim'))):
        name = os.path.basename(p)[:-4]
        types = dim.types(p)
        dims.append({'name': name, 'elements': sum(types.values()), 'types': types, 'hierarchies': len(_dim_files(data, name)) - 1, 'cubes': used.get(name, [])})
    cubes.sort(key=lambda c: -c['bytes'])
    return {'cubes': cubes, 'dimensions': dims}


def elements(data, dimension):
    """[(name, type, number of children)] of the main hierarchy, in file order."""
    return list(dim.entries(os.path.join(data, dimension + '.dim')))


def hierarchies(data, dimension):
    """Names of the dimension's hierarchies, the main one (named as the dimension) first."""
    return [os.path.basename(p)[:-4] for p in _dim_files(data, dimension)]


def children(data, dimension, name=None, hierarchy=None):
    """[(name, type, number of children, weight)] directly below one element of a hierarchy
    (None: the main one), with name None its top elements."""
    path = _dim_files(data, dimension)[0]
    if hierarchy not in (None, dimension):
        path = os.path.join(data, dimension + '}hiers', hierarchy + '.dim')
        if os.path.basename(hierarchy) != hierarchy or not os.path.exists(path):
            raise KeyError(f'{dimension} has no hierarchy {hierarchy}')
    return dim.children(path, name)


ADMIN_GROUPS = ('ADMIN', 'DataAdmin', 'SecurityAdmin', 'OperationsAdmin')


def admins(data):
    """Users in one of TM1's administrator groups (`}ClientGroups`), in `}Clients` order."""
    path = os.path.join(data, '}ClientGroups.cub')
    if not os.path.exists(path):
        return []
    c = cub.read_head(path)
    ju, jg = _at(c, '}Clients', '}Groups')
    names = {i: _plain(n) for n, i in c.tables[ju]}
    groups = {i for n, i in c.tables[jg] if text.key(_plain(n)) in {text.key(g) for g in ADMIN_GROUPS}}
    found = {text.key(names[co[ju]]) for co, v in cub.cells(path) if co[jg] in groups and v}
    return [n for n in users(data) if text.key(n) in found]


def remove_feeders(data, cube=None):
    """Delete the stored feeders (`<cube>.feeders`, written with `PersistentFeeders=T`) of one cube or of all.
    The server checks them against the time stamps of the cube files, which a copy renews: it then
    reports `Persistent Feeder error`, deletes all feeder files and rebuilds them. Without the files
    it rebuilds them without an error."""
    removed = []
    for f in os.listdir(data):
        if (f.lower() == f'{cube}.feeders'.lower() if cube else f.lower().endswith('.feeders')) and os.path.isfile(os.path.join(data, f)):
            os.remove(os.path.join(data, f))
            removed.append(os.path.join(data, f))
    return removed


PRIVATE = ('}vues', '}subs', '}sandboxes')


def _private_folders(data, keep, gone, dry=False):
    """Remove the private folders (`data/<user>/`, in a namespace `data/<namespace>/<user>/`) of
    everybody but `keep`: private views, subsets and sandboxes hold what a person picked, often
    by name. The folders of the users in `gone` go as a whole (`keep` and `gone` as text.key). Folders of users the server no
    longer knows (it leaves them behind, named after the person, most of them empty) go if they
    hold nothing else; other folders (a backup copy, the namespace itself) stay.
    Returns the removed folders; with dry only the folders that would go.
    """
    changed = []

    def private(p):
        return [f for f in os.listdir(p) if f.lower().endswith(PRIVATE) and os.path.isdir(os.path.join(p, f))]

    def visit(parent, top, empties):
        for name in os.listdir(parent):
            p = os.path.join(parent, name)
            if '}' in name or not os.path.isdir(p) or text.key(name) in keep:
                continue
            inside = os.listdir(p)
            if text.key(name) not in gone and (len(private(p)) < len(inside) or not inside and not empties):  # nobody's private folder
                if top:
                    # a namespace is known by a user's folder in it; only there an empty folder is a user's too
                    below = [f for f in inside if os.path.isdir(os.path.join(p, f))]
                    visit(p, False, any(text.key(f) in gone or text.key(f) in keep or private(os.path.join(p, f)) for f in below))
                continue
            if not dry:
                shutil.rmtree(p)
            changed.append(p)

    visit(data, True, True)
    return changed


def residues(data, names, gones=(), zipped=None):
    """{name: [files below data that still contain it]} for names that should be gone.

    Searches the bytes of every file as a whole word, ignoring case and spaces as TM1
    does (text.key), and the members of zip files (`.xlsx`). A hit may also be another dimension's
    element of the same name. gones: Gone of keep_elements steps, their names reported as
    text.key. zipped: the names searched in zip files, None for all; a run passes the
    renamed ones, as nothing removes a deleted name from a workbook.

    shortcut: above MANY names of a Gone that are not one word token, these are not
    searched outside .dim and .cub; a word name of a Gone written with spaces there
    ('KAM 05') is missed.

    Files are searched in parallel processes, largest first, when there is no Gone and
    the files hold more than PARALLEL bytes.
    """
    canon, search = _searcher(names, gones, zipped)
    if search is None:
        return {}
    paths = [os.path.join(folder, f) for folder, _, files in os.walk(data) for f in sorted(files)]
    sizes = {p: os.path.getsize(p) for p in paths}
    workers = min(os.cpu_count() or 1, WORKERS)
    # shortcut: a Gone tests by hash(), which differs between processes; with one the search stays in one process
    if gones or workers < 2 or sum(sizes.values()) <= PARALLEL:
        found = {p: search(p) for p in paths}
    else:
        import concurrent.futures
        big = sorted(paths, key=sizes.get, reverse=True)  # the largest file sets the floor: start it first
        with concurrent.futures.ProcessPoolExecutor(workers, initializer=_search_init, initargs=(list(names), zipped)) as pool:
            found = dict(zip(big, pool.map(_search_in, big)))
    out = {}
    for p in paths:
        for n in found[p]:
            out.setdefault(canon.get(n, n), []).append(os.path.relpath(p, data))
    return out


PARALLEL = 256 << 20  # below this many bytes starting the processes costs more than it saves
WORKERS = 4  # 24.8 GB model: 4 as fast as 8 (129 s, 139 s), with 225 instead of 381 MB
_search = None


def _search_init(names, zipped):
    global _search
    _search = _searcher(names, (), zipped)[1]


def _search_in(p):
    return _search(p)


def _searcher(names, gones, zipped):
    """(canon, search) for residues: canon maps text.key to the name given, search(path)
    gives the keys found in one file. search is None when there is nothing to search."""
    import zipfile

    canon = {text.key(n): n for n in names}
    if not canon and not gones:
        return canon, None
    zkeys = {text.key(n) for n in zipped or ()}
    # plain names by set lookup of word tokens, the others by one regular expression
    word = re.compile(rb'[A-Za-z0-9_]+')
    needles = [k.encode('utf-8', 'surrogateescape') for k in canon]
    ascii_only = all(n.isascii() for n in needles) and all(g.ascii for g in gones)
    plain = {n for n in needles if word.fullmatch(n)}

    many = len(needles) > MANY
    odd = [n for n in needles if n not in plain]
    longest = max(map(len, plain), default=0)
    spaced_run = re.compile(rb'[A-Za-z0-9_]+(?: +[A-Za-z0-9_]+)+')

    def joined(low):  # word names written with spaces ('KAM 05' for KAM05): consecutive words put together
        out = set()
        for m in spaced_run.finditer(low):
            ws = m.group().split()
            for i in range(len(ws)):
                s = ws[i]
                for w in ws[i + 1:]:
                    s += w
                    if len(s) > longest:
                        break
                    out.add(s)
        return out
    gone_odd = [k.encode('utf-8', 'surrogateescape') for g in gones for k in g.odd if k not in g.excluded]

    def known(k):  # k: text.key of a name
        return k in canon or any(k in g for g in gones)


    def maybe(p, **part):  # a Gone has no names to search the bytes for: every file may hold one
        return bool(gones) or _mentions(p, canon, **part)

    def found(b):
        low = _lower(b, ascii_only)
        flat = low.replace(b' ', b'')
        if many:  # millions of names (shrinking a large dimension): word names by set, the others one by one
            # shortcut: above MANY names that are not word characters only, these are not searched outside .dim and .cub
            near = list((set(word.findall(low)) | joined(low)) & plain) + ([n for n in odd if n in flat] if len(odd) <= MANY else [])
        else:
            near = [n for n in needles if n in flat]  # substring tests are far cheaper than splitting into words
        near += [n for n in gone_odd if n in flat]
        if not near and not gones:  # nothing to split into words for
            return set()
        tokens = set(word.findall(low))
        extra = {t for t in tokens if known(t.decode('utf-8', 'surrogateescape')) and t not in plain} if gones else set()
        if not near:
            return {h.decode('utf-8', 'surrogateescape') for h in extra}
        hits = (tokens & plain) | extra
        rest = sorted((n for n in near if n not in hits), key=len, reverse=True)
        if rest:  # spaces between any two letters, as in 'User 1' for user1
            spaced = (b' *'.join(re.escape(n[i:i + 1]) for i in range(len(n))) for n in rest)
            rx = re.compile(rb'(?<![A-Za-z0-9_])(' + b'|'.join(spaced) + rb')(?![A-Za-z0-9_])')
            hits |= {m.group(1).replace(b' ', b'') for m in rx.finditer(low)}
        return {h.decode('utf-8', 'surrogateescape') for h in hits}

    def parsed(f, p):
        """Names and text values of a .cub or .dim (also backups) as read, None for other files.
        A byte search misses names in them: the byte after a name may be a letter or digit.
        Cubes are streamed, so large ones fit."""
        kind = BACKUP.sub('', f).lower()[-4:]
        try:
            if (kind == '.dim' or kind == '.cub') and not maybe(p):
                return set()  # names in either are their bytes: none there, no hit
            if kind == '.dim':
                if dim.second_layout(p):  # the rename history of that layout names elements too
                    d = dim.load(p)
                    return {k for k in {text.key(e.name) for e in d.elements} | {text.key(t) for _, ts in d.records for t in ts} if known(k)}
                if gones:
                    return {k for e, _, _ in dim.entries(p) for k in [text.key(e)] if known(k)}
                return {k for _, k in _keyed(p, list(canon.values()))}
            if kind == '.cub':
                hits = set()
                with open(p, 'rb') as f:
                    o = cub._offset(f)[2]
                if maybe(p, end=o):  # the element tables: millions of entries, read only on a hit
                    cub.table_names(p, lambda _, n, __: hits.add(k) if known(k := text.key(_plain(n))) else None)
                # a text cell holding a name holds its bytes: without them among the cells no cell needs parsing
                for texts in cub.texts(p) if maybe(p, start=o) else ():
                    hits |= {k for v in texts for k in [text.key(v)] if known(k)} | found(b'\n'.join(v.encode('utf-8', 'surrogateescape') for v in texts))  # newline: no word character, so names do not run across two texts
                return hits
        except MemoryError:
            raise
        except Exception:  # a file the readers do not understand is searched as bytes
            pass
        return None

    def search(p):
        hits = parsed(os.path.basename(p), p)
        if hits is not None:
            return hits
        # feeders, rawstores and large blobs are searched in pieces; zip members whole, one at a time
        if zipfile.is_zipfile(p):
            if zipped is not None and not zkeys:
                return set()
            with zipfile.ZipFile(p) as z:
                hits = set().union(*(found(z.read(i)) for i in z.infolist()))
            return hits & zkeys if zipped is not None else hits
        return set().union(*map(found, _pieces(p)))
    return canon, search


def anonymize_attribute(data, dimension, attribute, pattern):
    """Replace the stored text values of one attribute, such as a person in charge.
    Equal values get equal replacements ('Person {n}', n counted by first appearance),
    so grouping by the attribute still works. Returns the changed files.
    """
    kinds = attributes(data, dimension)
    if attribute not in kinds:
        raise KeyError(f'no attribute {attribute!r} in {dimension}')
    if kinds[attribute] == 'n':
        raise ValueError(f'{attribute} is numeric')
    new = {}

    def plan(c):
        (ja,) = _at(c, '}ElementAttributes_' + dimension)
        at = {i: n for n, i in c.tables[ja]}

        def cell(co, v):
            if at[co[ja]] == attribute and isinstance(v, str):
                return co, new.setdefault(v, pattern.format(n=len(new) + 1))
            return co, v
        return cell

    return _stream(os.path.join(data, '}ElementAttributes_' + dimension + '.cub'), plan)


KEEP = ('Admin',)


def users(data):
    """Names in `}Clients`, [] for a data folder without it: the server then starts with `Admin` alone."""
    return [n for n, _, _ in elements(data, '}Clients')] if os.path.exists(os.path.join(data, '}Clients.dim')) else []


def delete_clients(data, keep=KEEP, force=False, sandboxes=True):
    """Delete every user except `keep`, with group memberships, properties and entry in the
    performance monitor. Text cells in other cubes whose value is a deleted user's name (a
    comment author) stay: searching all cells cost 40 min on a 24 GB model; the residue
    search names them. Only the users in `keep` keep their private views, subsets and
    sandboxes (see _private_folders);
    they also keep name and password. With sandboxes False the kept users lose their sandboxes
    (`<user>/}sandboxes`, also in a namespace folder): what they hold names elements and users of
    the source. Refuses users that rules, processes or views mention,
    unless force is set, and a `keep` that leaves nobody. Returns the changed files and folders.
    """
    keep = {text.key(k) for k in keep}
    names = [n for n in users(data) if text.key(n) not in keep]
    if names and len(names) == len(users(data)):
        raise ValueError(f'no user would be left: nobody is named in keep {sorted(keep)}')
    changed = []
    if names:
        changed += delete_elements(data, '}Clients', names, force=force)
        if os.path.exists(os.path.join(data, '}PerfClients.dim')):
            gone = {text.key(n) for n in names}
            perf = {n for n, _, _ in elements(data, '}PerfClients') if text.key(n) in gone}
            if perf:
                changed += delete_elements(data, '}PerfClients', perf, force=True)
    changed += _private_folders(data, keep, {text.key(n) for n in names})
    if not sandboxes:  # shortcut: not checked with a server; a user without that folder is one who never made a sandbox
        for parent in [data] + [os.path.join(data, f) for f in os.listdir(data) if '}' not in f and os.path.isdir(os.path.join(data, f))]:
            for f in os.listdir(parent):
                box = os.path.join(parent, f, '}sandboxes')
                if text.key(f) in keep and os.path.isdir(box):
                    shutil.rmtree(box)
                    changed.append(box)
    return changed


def randomize_cube(data, cube, seed, spread=0.3, where=None):
    """Scale the stored numbers of a cube by a random factor in [1 - spread, 1 + spread].

    Cells stay where they are: no cell is added or removed, so feeders and the
    zero pattern keep working. Text cells and the sign stay; whole numbers stay
    whole and never become zero. Small whole numbers therefore often keep their
    value (1 stays 1 at the default spread). The factor depends only on seed, cube and the
    element names of the cell, so a repeated run gives the same values.
    `where` limits the change: {dimension: element names}; a consolidation stands
    for all elements below it. Returns the number of changed cells.
    """
    import hashlib
    import math
    import struct

    if not 0 < spread < 1:
        raise ValueError('spread must be between 0 and 1')
    path = os.path.join(data, cube + '.cub')
    count = 0

    def plan(c):
        # names encoded once: the hashed bytes are the same as joining and encoding per cell
        names = [{i: n.encode('utf-8', 'surrogateescape') for n, i in t} for t in c.tables]
        checks = [(j, a) for j, a in enumerate(_cell_filter(data, c, where)) if a is not None]  # only the filtered dimensions
        key = f'{seed}\0{cube}'.encode()
        if len(key) > 64:  # blake2b keys end at 64 bytes; short keys stay as they were, so are their values
            key = hashlib.blake2b(key).digest()
        logical = sorted(range(len(c.dims)), key=lambda j: c.order[j])  # same factor after the dimensions were reordered
        keyed = hashlib.blake2b(key=key, digest_size=8)  # copied per cell: cheaper than keying anew
        free = not checks

        def number(co, v):
            nonlocal count
            if math.isfinite(v) and (free or all(co[j] in a for j, a in checks)):  # inf and NaN stay
                h = keyed.copy()
                h.update(b'\0'.join([names[j][co[j]] for j in logical]))
                h = h.digest()
                new = v * (1 - spread + 2 * spread * struct.unpack('<Q', h)[0] / 2 ** 64)
                if v == int(v):
                    new = float(round(new)) or (1.0 if v > 0 else -1.0)
                count += new != v
                v = new
            return v
        return number

    cub.rewrite_numbers(path, plan)  # only the 8 bytes of each number change
    return count
