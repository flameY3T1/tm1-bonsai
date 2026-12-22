"""Compare two data directories of a TM1 model offline, for example a backup with
today's state: what files, elements, cells and rules differ. Reads only.

Cells are matched by element names, not by index: two versions of a cube number
their elements differently. Files with the same bytes are not read further.

    python3 -m tm1files.compare <data A> <data B> > diff.json
"""
from bisect import bisect_left
import filecmp
import json
import math
import multiprocessing
from collections import Counter
from operator import getitem, itemgetter
import os
import pickle
import queue
import threading
from concurrent.futures import ThreadPoolExecutor
import sys
import tempfile
import time

from . import cub, dim, model, objects

WORKERS = max(1, min(8, (os.cpu_count() or 2) // 2))  # processes at once: one per physical core (cpu_count counts both threads of a core)
READERS = 4  # files read at once in the byte comparison: reading waits on the disk, threads overlap it
PARALLEL = 256 << 20  # bytes of changed cubes below which starting processes costs more than it saves
SPLIT = 512 << 20  # cubes above this many bytes are compared in parts by several processes
PART_CELLS = 8_000_000  # cells of A per part
CELLS_PER_PASS = 1_000_000  # cells of A held at once when versions order elements differently, about 250 MB
EXAMPLES = 50      # cells and names listed per cube or dimension and kind
TEXT_LIMIT = 2_000_000


def derived(name):
    """Transaction logs, stored feeders and timestamped backups (`KAM.dim.20261003062946`):
    not part of the model, the comparison skips them; a run copies only the feeders."""
    n = name.lower()
    return n.startswith('tm1rawstore.') or n.endswith('.feeders') or bool(model.BACKUP.search(n))


def model_copies(src):
    """Folders of the data folder with .cub or .dim files of their own, such as a server backup
    (TM1Backup_<time>): the server loads none of them, so a run neither copies nor checks them,
    and the comparison skips them.
    Folders of the server's own (}applications, <dim>}hiers) and users' folders hold none."""
    def holds_model(path):
        try:
            return any(f.name.lower().endswith(('.cub', '.dim')) for f in os.scandir(path))
        except OSError:  # unreadable: as os.walk, which skips it
            return False
    return sorted(e.name for e in os.scandir(src) if e.is_dir() and '}' not in e.name and holds_model(e.path))


def _files(data):
    out = set()
    skip = set(model_copies(data))
    for folder, dirs, names in os.walk(data):
        if folder == data:
            dirs[:] = [d for d in dirs if d not in skip]
        for n in names:
            if not derived(n):
                out.add(os.path.relpath(os.path.join(folder, n), data).replace(os.sep, '/'))
    return out


def _text(path):
    """Lines of a text file, None for binary or large files."""
    if os.path.getsize(path) > TEXT_LIMIT:
        return None
    with open(path, 'rb') as f:
        raw = f.read()
    if b'\0' in raw:
        return None
    return raw.decode('utf-8', 'replace').lstrip('﻿').splitlines()


def _object(rel):
    """Name of a dimension or hierarchy file: 'Customer' or 'Customer:KAM'."""
    rel = rel[:-4]
    return rel.replace('}hiers/', ':') if '}hiers/' in rel else rel


def compare_dim(pa, pb):
    a, b = dim.load(pa).elements, dim.load(pb).elements
    na, nb = [e.name for e in a], [e.name for e in b]
    sa, sb = set(na), set(nb)
    ta, tb = {e.name: e for e in a}, {e.name: e for e in b}

    def kids(e, names):
        return [(names[k], w) for k, w in e.children]

    def parents(els, names):  # element -> {parent: weight}
        p = {}
        for e in els:
            for k, w in e.children:
                p.setdefault(names[k], {})[e.name] = w
        return p
    up_a, up_b = parents(a, na), parents(b, nb)
    retyped = [[n, ta[n].type, tb[n].type] for n in na if n in sb and ta[n].type != tb[n].type]
    children = [n for n in na if n in sb and kids(ta[n], na) != kids(tb[n], nb)]
    added, removed = [n for n in nb if n not in sa], [n for n in na if n not in sb]
    moved = [n for n in na if n in sb and up_a.get(n, {}).keys() != up_b.get(n, {}).keys()]
    reweighted = [n for n in na if n in sb and up_a.get(n, {}).keys() == up_b.get(n, {}).keys() and up_a.get(n, {}) != up_b.get(n, {})]
    resorted = sum(dict(kids(ta[n], na)) == dict(kids(tb[n], nb)) for n in children)

    def row(kind, n):  # one element as a consultant reads it: where it hangs in A and in B
        x, y = up_a.get(n, {}), up_b.get(n, {})
        return {'kind': kind, 'element': n, 'type_a': ta[n].type if n in ta else None, 'type_b': tb[n].type if n in tb else None,
                'gone': [[p, w] for p, w in x.items() if p not in y][:EXAMPLES], 'came': [[p, w] for p, w in y.items() if p not in x][:EXAMPLES],
                'weight': [[p, w, y[p]] for p, w in x.items() if p in y and y[p] != w][:EXAMPLES]}
    rows = [row(kind, n) for kind, ns in (('new', added), ('deleted', removed), ('type', [n for n, _, _ in retyped]),
                                          ('moved', moved), ('weight', reweighted)) for n in ns[:EXAMPLES]]
    return {'elements_a': len(a), 'elements_b': len(b), 'added': len(added), 'removed': len(removed),
            'retyped': len(retyped), 'children': len(children), 'moved': len(moved), 'reweighted': len(reweighted),
            'resorted': resorted, 'rows': rows, 'tree': _changed_tree(rows, a, na, b, nb, up_a, up_b, sa, sb),
            'added_names': added[:EXAMPLES], 'removed_names': removed[:EXAMPLES],
            'retyped_names': retyped[:EXAMPLES], 'children_names': children[:EXAMPLES]}


TREE_NODES = 2000  # nodes of the tree of changed branches; an element under several parents counts each time


def _changed_tree(rows, a, na, b, nb, up_a, up_b, sa, sb):
    """The changed parent-child links of rows and every consolidation above them, A and B
    merged, as the hierarchy a consultant knows: [{name, state, link, weight, children}].
    state: new, deleted or None; link (from the parent): came, gone, weight or None;
    weight: of the link, [A, B] for a changed one. Unchanged siblings are left out."""
    links = {}
    for x in rows:
        for p, w in x['gone']:
            links[p, x['element']] = ('gone', w)
        for p, w in x['came']:
            links[p, x['element']] = ('came', w)
        for p, wa, wb in x['weight']:
            links[p, x['element']] = ('weight', [wa, wb])
    keep, todo = {c for _, c in links}, [p for p, _ in links]
    while todo:  # up from the parents of changed links only, so a moved leaf does not drag its unchanged parents in
        n = todo.pop()
        if n not in keep:
            keep.add(n)
            todo.extend(up_a.get(n, {}))
            todo.extend(up_b.get(n, {}))
    down = {}  # parent -> {child: weight}, B's order first, then what only A has
    for els, names in ((b, nb), (a, na)):
        for e in els:
            if e.name in keep:
                for k, w in e.children:
                    if names[k] in keep:
                        down.setdefault(e.name, {}).setdefault(names[k], w)
    below = {c for kids in down.values() for c in kids}
    left = [TREE_NODES]

    def node(n, link, w):
        left[0] -= 1
        return {'name': n, 'state': 'new' if n not in sa else 'deleted' if n not in sb else None, 'link': link, 'weight': w,
                'children': [node(c, *links.get((n, c), (None, cw))) for c, cw in down.get(n, {}).items() if left[0] > 0]}
    return [node(n, None, 1.0) for n in dict.fromkeys(nb + na) if n in keep and n not in below and left[0] > 0]


def _by_index(t):
    """[name per index] of an element table, None in gaps: lists, as tables can hold
    hundreds of thousands of elements."""
    out = [None] * (max((i for _, i in t), default=0) + 1)
    for n, i in t:
        out[i] = n
    return out


def _rising(t):
    last = -1
    for x in t:
        if x is not None:
            if x <= last:
                return False
            last = x
    return True


class _Match:
    """Two versions of one cube prepared for matching by element names, and what the match
    found so far: counts, examples, differing cells per element, totals per measure.

    Side 'a' holds coordinates in A's numbering and dimension order, side 'b' in B's;
    into_a puts B's coordinates into A's (None where A lacks the element). When B stores the
    same dimensions in another order (reordered in TM1), into_a reorders them too."""

    def __init__(self, pa, pb):
        ha, hb = cub.read_head(pa), cub.read_head(pb)
        self.pa, self.pb = pa, pb
        self.da, self.db = [d for d, _ in ha.dims], [d for d, _ in hb.dims]
        self.same_dims = sorted(self.da) == sorted(self.db)
        if not self.same_dims:
            return
        nd = self.nd = len(self.da)
        perm = self.perm = [self.db.index(d) for d in self.da]  # position in B of A's dimension j
        names_a = [_by_index(t) for t in ha.tables]
        names_b = [_by_index(t) for t in hb.tables]
        trans, self.only_a = [], []  # per dimension: B index -> A index (None: only B has it); A index -> 1 if only A has it
        for j in range(nd):
            ia = {n: i for n, i in ha.tables[j]}
            trans.append([None if n is None else ia.get(n) for n in names_b[perm[j]]])
            del ia
            inb = {n for n, _ in hb.tables[perm[j]]}
            self.only_a.append(bytearray(n is not None and n not in inb for n in names_a[j]))
            del inb
        self.flagged = [(j, f) for j, f in enumerate(self.only_a) if any(f)]  # usually one or two dimensions lost elements
        self.stream = self.da == self.db and ha.order == hb.order and all(map(_rising, trans))
        ha.tables = hb.tables = None
        # map runs in C, this is per cell of B
        self.into_a = lambda co: tuple(map(getitem, trans, map(co.__getitem__, perm)))
        self.names = {'a': names_a, 'b': names_b}
        self.pos = {'a': range(nd), 'b': perm}  # where A's dimensions are in a side's coordinates
        # differing cells per element, by index: counting by name in note() costs too much
        self.hits = {'a': [[0] * len(t) for t in names_a], 'b': [[0] * len(t) for t in names_b]}
        self.pend = {'a': [], 'b': []}  # coordinates of differing cells, counted in batches
        self.jm = ha.order.index(max(ha.order))  # the logical last dimension, the measures by TM1 convention
        self.qm = perm[self.jm]
        self.sum_a, self.sum_b = [0.0] * len(names_a[self.jm]), [0.0] * len(names_b[self.qm])
        self.r = {'status': 'cells', 'dimensions_a': self.da, 'dimensions_b': self.db, 'reordered': self.da != self.db,
                  'cells_a': 0, 'cells_b': 0, 'added': 0, 'removed': 0, 'changed': 0, 'passes': 0, 'examples': []}
        self.shown = {'added': 0, 'removed': 0, 'changed': 0}

    def a_only(self, co):
        for j, f in self.flagged:
            if f[co[j]]:
                return True
        return False

    def flush(self):
        for side, cos in self.pend.items():
            for q in range(self.nd):  # Counter counts in C: a Python loop over 13 dimensions per cell cost a third of the time
                hq = self.hits[side][q]
                for x, c in Counter(map(itemgetter(q), cos)).items():
                    hq[x] += c
            cos.clear()

    def note(self, kind, side, co, a, b):
        self.r[kind] += 1
        cos = self.pend[side]
        cos.append(co)
        if len(cos) >= 1 << 16:
            self.flush()
        if self.shown[kind] < EXAMPLES:
            self.shown[kind] += 1
            names = self.names[side]
            self.r['examples'].append({'kind': kind, 'cell': [names[q][co[q]].replace('\t', ':') for q in self.pos[side]], 'a': _json(a), 'b': _json(b)})

    def read_a(self, start=None, hi=None, tick=None, where=''):
        """A's cells from start (a checkpoint) up to the key hi as (key, coordinates, value), its
        key in A's numbering; cells of elements only A has are counted as removed here. The hot
        loop when B lost elements: most cells end here, so no call per cell."""
        r, sums, cos, n, gone = self.r, self.sum_a, self.pend['a'], 0, 0
        jm = self.jm
        for co, v in cub.cells(self.pa, start=start):
            if hi is not None and co >= hi:
                break
            n += 1
            if not n & 0x1FFFF and tick:
                tick(f'{n:,} cells of A read{where}')
            if v.__class__ is float:
                sums[co[jm]] += v
            if self.flagged and self.a_only(co):
                if self.shown['removed'] < EXAMPLES:
                    self.note('removed', 'a', co, v, None)
                    continue
                gone += 1
                cos.append(co)
                if len(cos) >= 1 << 16:
                    self.flush()
            else:
                yield co, co, v
        r['cells_a'] += n
        r['removed'] += gone

    def keyed_b(self, start=None):
        """B's cells from start as (key in A's numbering, coordinates, value)."""
        into_a = self.into_a
        for co, v in cub.cells(self.pb, start=start):
            yield into_a(co), co, v

    def read_b(self, cells):
        """Cells of keyed_b, counted and summed; cells of elements only B has are counted as
        added here, the others are passed on."""
        r, sums, qm = self.r, self.sum_b, self.qm
        for k, co, v in cells:
            r['cells_b'] += 1
            if v.__class__ is float:
                sums[co[qm]] += v
            if None in k:
                self.note('added', 'b', co, None, v)
            else:
                yield k, co, v

    def raw(self):
        """The result with per dimension the differing cells per element name and the totals of
        A and B per measure, both merged by name: for _finish, or for _merge when a part."""
        self.flush()
        r, perm = self.r, self.perm
        names_a, names_b = self.names['a'], self.names['b']
        r['hits'] = []
        for j in range(self.nd):
            c = {}
            for names, h in ((names_a[j], self.hits['a'][j]), (names_b[perm[j]], self.hits['b'][perm[j]])):
                for i, x in enumerate(h):
                    if x:
                        c[names[i]] = c.get(names[i], 0) + x
            r['hits'].append(c)
        r['of'] = [len(set(filter(None, names_a[j])) | set(filter(None, names_b[perm[j]]))) for j in range(self.nd)]
        t = {}
        for names, s, side in ((names_a[self.jm], self.sum_a, 0), (names_b[self.qm], self.sum_b, 1)):
            for i, v in enumerate(s):
                if v:
                    t.setdefault(names[i], [0.0, 0.0])[side] += v
        r['sums'], r['measure'] = t, self.da[self.jm]
        return r


def compare_cub(pa, pb, per_pass=None, tick=None, tmp_root=None):
    """Cells added, removed and changed, matched by element names.

    When every dimension keeps the order of the elements both versions have, both
    files are walked side by side (_stream): memory does not depend on the cube. Else
    (_slices) A is cut by a hash of the cell into slices of about per_pass cells each.
    Examples name the elements in A's dimension order. tick(text), if given, is called
    every 2**17 cells of A. Temp files go below tmp_root (default: the system's temp folder)."""
    m = _Match(pa, pb)
    if not m.same_dims:
        return {'status': 'dimensions changed', 'dimensions_a': m.da, 'dimensions_b': m.db, 'cells_a': cub.count(pa), 'cells_b': cub.count(pb)}
    if m.stream:
        _stream(m, {}, tick)
    else:
        _slices(m, per_pass or CELLS_PER_PASS, tick, tmp_root)
    return _finish(m.raw())


def _part(pa, pb, part, tick=None):
    """One part of a cube from _plan, walked side by side; the raw result, for _merge."""
    m = _Match(pa, pb)
    _stream(m, part, tick)
    return m.raw()


def _stream(m, part, tick):
    """Both files side by side. part ({} for the whole cube): A from its place 'a' up to the key
    'hi', B from its place 'b' with the cells whose key (or the key before, for cells only B
    has) lies in [lo, hi); 'before' is the key of the cell before B's place."""
    hi = part.get('hi')

    def owned(cells):
        last, lo = part.get('before', ()), part.get('lo', ())
        for k, co, v in cells:
            if None in k:  # belongs to the part of the key before it
                if last < lo:
                    continue
            else:
                if k <= last:
                    raise ValueError(f'{m.pb}: cells not in the order of {m.pa}')
                last = k
                if k < lo:
                    continue
                if hi is not None and k >= hi:
                    break
            yield k, co, v
    ga, gb = m.read_a(part.get('a'), hi, tick), m.read_b(owned(m.keyed_b(part.get('b'))))
    x, y = next(ga, None), next(gb, None)
    while x is not None or y is not None:
        if y is None or (x is not None and x[0] < y[0]):
            m.note('removed', 'a', x[1], x[2], None)
            x = next(ga, None)
        elif x is None or y[0] < x[0]:
            m.note('added', 'b', y[1], None, y[2])
            y = next(gb, None)
        else:
            if _differ(x[2], y[2]):
                m.note('changed', 'b', y[1], x[2], y[2])
            x, y = next(ga, None), next(gb, None)


def _slices(m, per_pass, tick, tmp_root):
    """Slices by a hash of the cell, about per_pass cells of A each: one read of each file
    sorts its cells into a temp file per slice, then each slice is matched in memory. Temp
    space: about the cells of both files. Slicing by the first coordinate failed when one
    element alone held tens of millions of cells; reading both files once per slice took
    hours on cubes of 100 million cells."""
    n = m.r['passes'] = max(1, -(-cub.count(m.pa) // per_pass))
    nd, width = m.nd, [len(t).bit_length() for t in m.names['a']]
    shift = [sum(width[j + 1:]) for j in range(nd)]

    def key(co):  # one int per cell keeps the memory of a slice low
        k = 0
        for j, x in enumerate(co):
            k |= x << shift[j]
        return k

    def unkey(k):
        return tuple((k >> shift[j]) & ((1 << width[j]) - 1) for j in range(nd))

    def slice_of(k):  # multiplicative hash spreads neighbouring keys over all slices
        return (k * 0x9E3779B97F4A7C15 & 0xFFFFFFFFFFFFFFFF) % n
    with tempfile.TemporaryDirectory(prefix='tm1compare-', dir=tmp_root) as tmp:
        def spill(side, cells):
            buf, held = [[] for _ in range(n)], 0

            def flush():
                for s, b in enumerate(buf):
                    if b:
                        with open(os.path.join(tmp, f'{side}{s}'), 'ab') as f:
                            pickle.dump(b, f, pickle.HIGHEST_PROTOCOL)
                        b.clear()
            for k, _, v in cells:
                k = key(k)
                buf[slice_of(k)].append((k, v))
                held += 1
                if held >= per_pass:
                    flush()
                    held = 0
            flush()

        def load(side, s):
            try:
                with open(os.path.join(tmp, f'{side}{s}'), 'rb') as f:
                    while True:
                        yield from pickle.load(f)
            except (FileNotFoundError, EOFError):
                return
        spill('a', m.read_a(tick=tick, where=', sorting into slices'))
        spill('b', m.read_b(m.keyed_b()))
        for s in range(n):
            if tick:
                tick(f'slice {s + 1} of {n}')
            cells = dict(load('a', s))
            for k, v in load('b', s):
                old = cells.pop(k, cells)
                if old is cells:
                    m.note('added', 'a', unkey(k), None, v)
                elif _differ(old, v):
                    m.note('changed', 'a', unkey(k), old, v)
            for k, v in cells.items():
                m.note('removed', 'a', unkey(k), v, None)


def _finish(r):
    """where and totals from the per-name counts and sums of _Match.raw or _merge."""
    hits, of, sums = r.pop('hits'), r.pop('of'), r.pop('sums')
    r['where'] = []
    for d, c, n in zip(r['dimensions_a'], hits, of):
        top = sorted(c.items(), key=lambda e: (-e[1], e[0]))[:10]  # ties by name: the same however the cube was cut
        r['where'].append({'dimension': d, 'elements': len(c), 'of': n, 'top': [[e.replace('\t', ':'), x] for e, x in top]})
    rows = list(sums.items())
    if len(rows) > 4 * EXAMPLES:
        rows = sorted(rows, key=lambda e: -abs(e[1][1] - e[1][0]))[:4 * EXAMPLES]
    r['totals'] = [[n.replace('\t', ':'), _json(a), _json(b)] for n, (a, b) in rows]
    return r


def _merge(parts):
    """One result from the raw results of a cube's parts, in their order: counts and sums
    added, examples the first EXAMPLES per kind as one walk would list them."""
    r, shown = dict(parts[0]), {'added': 0, 'removed': 0, 'changed': 0}
    r['examples'], r['hits'], r['sums'] = [], [{} for _ in r['hits']], {}
    for k in ('cells_a', 'cells_b', 'added', 'removed', 'changed'):
        r[k] = sum(p[k] for p in parts)
    for p in parts:
        for e in p['examples']:
            if shown[e['kind']] < EXAMPLES:
                shown[e['kind']] += 1
                r['examples'].append(e)
        for c, pc in zip(r['hits'], p['hits']):
            for n, x in pc.items():
                c[n] = c.get(n, 0) + x
        for n, (a, b) in p['sums'].items():
            t = r['sums'].setdefault(n, [0.0, 0.0])
            t[0] += a
            t[1] += b
    return _finish(r)


def _plan(pa, pb, every):
    """Parts of a cube for several processes: None if the two files cannot be walked side
    by side, else [part]. A is cut at its checkpoints; each part starts B at the latest of
    B's checkpoints whose cell before lies below the part's first key in A."""
    m = _Match(pa, pb)
    if not m.same_dims or not m.stream:
        return None
    cps = cub.checkpoints(pa, every)
    if len(cps) < 2:
        return None
    starts = [((), None)]  # B's places as (key of the cell before, place): its start always, also when B is empty
    for off, cur in cub.checkpoints(pb, every)[1:]:
        k = m.into_a(cur)
        if None not in k:
            starts.append((k, (off, cur)))
    los = [next(cub.cells(pa, start=cp))[0] for cp in cps]
    parts = []
    for i, cp in enumerate(cps):
        lo = () if i == 0 else los[i]
        # starts ascend: B's cells are sorted and translate into A's order; the last below lo, () at least
        before, b = starts[max(bisect_left(starts, lo, key=itemgetter(0)) - 1, 0)]
        parts.append({'a': cp, 'b': b, 'before': before, 'lo': lo, 'hi': los[i + 1] if i + 1 < len(cps) else None})
    return parts


def _differ(a, b):
    return a != b and (a == a or b == b)  # NaN on both sides is the same cell


def _json(v):
    """A cell value for an example: inf and NaN as text, JSON has no number for them."""
    return str(v) if isinstance(v, float) and not math.isfinite(v) else v


def _text_item(rel, status, pa, pb):
    """One entry of texts: what the file is (objects.kind_of) and, when changed, its line diff
    and what changed in the terms of its kind; None for a changed binary or large file."""
    item = {'path': rel, 'status': status, **objects.kind_of(rel), 'plus': 0, 'minus': 0, 'diff': [], 'cut': False}
    if status != 'changed':
        return {**item, 'summary': ['only in ' + ('B' if status == 'added' else 'A')], 'detail': {}}
    la, lb = _text(pa), _text(pb)
    if la is None or lb is None:
        return None
    d = objects.diff(la, lb)
    item.update(plus=sum(1 for x in d if x.startswith('+')), minus=sum(1 for x in d if x.startswith('-')),
                diff=d[:objects.DIFF_LINES], cut=len(d) > objects.DIFF_LINES)
    return {**item, **objects.describe(item['kind'], la, lb, item.get('dimension'))}


def _same(pa, pb, stop, chunk=1 << 23):
    """Same bytes; read in 8 MB pieces (filecmp reads 8 KB, slow on /mnt/c). stop: a set Event ends it."""
    if os.path.getsize(pa) != os.path.getsize(pb):
        return False
    with open(pa, 'rb') as fa, open(pb, 'rb') as fb:
        while not stop.is_set():
            x = fa.read(chunk)
            if x != fb.read(chunk):
                return False
            if not x:
                return True
    return False


_QUEUE = None  # progress of the cube a worker compares, to the parent


def _init(q):
    global _QUEUE
    _QUEUE = q


def _progress(rel, prefix=''):
    return lambda t: _QUEUE.put((rel, prefix + t))


def _whole_job(rel, pa, pb, tmp, per_pass):
    return compare_cub(pa, pb, per_pass, tick=_progress(rel), tmp_root=tmp)


def _part_job(rel, pa, pb, i, part):
    return _part(pa, pb, part, tick=_progress(rel, f'part {i + 1}, '))


def _pooled(a, b, todo, sizes, tmp, workers, log, tick):
    """compare_cub of each cube in worker processes, largest first; {rel: result}. Cubes above
    SPLIT bytes are planned first (_plan) and then compared in parts, so the largest cube no
    longer sets the end alone. An exception in log (cancel) or in a worker ends all workers:
    the pool is terminated on leaving."""
    q, out, now, parts, pending = multiprocessing.Queue(), {}, {}, {}, []
    with multiprocessing.Pool(workers, _init, (q,)) as pool:
        def submit(kind, rel, f, *args):  # PART_CELLS and CELLS_PER_PASS go as arguments: spawned workers (Windows) do not see changes to it
            pending.append((kind, rel, pool.apply_async(f, args)))

        def whole(rel):
            submit('whole', rel, _whole_job, rel, os.path.join(a, rel), os.path.join(b, rel), tmp, CELLS_PER_PASS)
        for rel in sorted(todo, key=sizes.get, reverse=True):
            if sizes[rel] > SPLIT:
                submit('plan', rel, _plan, os.path.join(a, rel), os.path.join(b, rel), PART_CELLS)
            else:
                whole(rel)
        while pending:
            pending[0][2].wait(0.5)
            for job in [x for x in pending if x[2].ready()]:
                pending.remove(job)
                kind, rel, res = job
                val = res.get()  # a worker's exception comes up here
                if kind == 'plan' and val is None:
                    whole(rel)
                elif kind == 'plan':
                    parts[rel] = [None] * len(val)
                    for i, pt in enumerate(val):
                        submit(('part', i), rel, _part_job, rel, os.path.join(a, rel), os.path.join(b, rel), i, pt)
                    log(f'{rel[:-4]}: {len(val)} parts')
                else:
                    if kind != 'whole':
                        parts[rel][kind[1]] = val
                        if any(x is None for x in parts[rel]):
                            continue
                        val = _merge(parts.pop(rel))
                    out[rel] = val
                    now.pop(rel, None)
                    log(f'cube {len(out)} of {len(todo)} done: {rel[:-4]}')
            while True:
                try:
                    rel, t = q.get_nowait()
                except queue.Empty:
                    break
                if rel not in out:
                    now[rel] = t
            tick(f'{len(out)} of {len(todo)} cubes done; now ' + '; '.join(f'{r[:-4]}: {t}' for r, t in now.items()))
    return out


def compare(a, b, log=lambda _: None):
    """What differs between data directories a and b: {'files', 'dimensions', 'cubes', 'texts'}.

    Also compares the tm1s.cfg next to both directories when both have one."""
    last = [0.0]

    def tick(text):  # at most one progress line per second
        if time.monotonic() - last[0] >= 1:
            last[0] = time.monotonic()
            log(text)
    filecmp.clear_cache()  # it remembers by size and time, and a run gives changed files the source's time back
    log('listing files')
    fa, fb = _files(a), _files(b)
    both = sorted(fa & fb)
    sizes = {rel: os.path.getsize(os.path.join(a, rel)) for rel in both}
    total, done = sum(sizes.values()), 0
    log(f'comparing {len(both)} files byte by byte, {total / 1e6:,.0f} MB')
    same, changed, stop = 0, [], threading.Event()
    with ThreadPoolExecutor(READERS) as ex:
        try:
            for i, (rel, eq) in enumerate(zip(both, ex.map(lambda r: _same(os.path.join(a, r), os.path.join(b, r), stop), both)), 1):
                if eq:
                    same += 1
                else:
                    changed.append(rel)
                done += sizes[rel]
                tick(f'files: {done / 1e6:,.0f} of {total / 1e6:,.0f} MB, {i} of {len(both)} files')
        finally:
            stop.set()  # on cancel: reads still running end at their next piece
            ex.shutdown(cancel_futures=True)
    todo = [rel for rel in changed if rel.lower().endswith('.cub') and '/' not in rel]
    log(f'{len(changed)} files differ, {len(todo)} of them cubes')
    workers = min(WORKERS, len(todo))
    with tempfile.TemporaryDirectory(prefix='tm1compare-') as tmp:  # owned here: killed workers do not clean up
        if workers > 1 and sum(sizes[rel] for rel in todo) > PARALLEL:
            log(f'comparing {len(todo)} cubes in {workers} processes, largest first')
            cubes = _pooled(a, b, todo, sizes, tmp, workers, log, tick)
        else:
            cubes = {}
            for i, rel in enumerate(todo, 1):
                head = f'cube {i} of {len(todo)}: {rel[:-4]}, {sizes[rel] / 1e6:,.0f} MB'
                log(head)
                cubes[rel] = compare_cub(os.path.join(a, rel), os.path.join(b, rel), tick=lambda t: tick(f'{head}, {t}'), tmp_root=tmp)

    out = {'a': a, 'b': b, 'files': {'added': sorted(fb - fa), 'removed': sorted(fa - fb), 'changed': changed, 'same': same},
           'dimensions': [], 'cubes': [], 'texts': []}
    for rel in sorted((fa ^ fb) | set(changed)):
        status = 'added' if rel not in fa else 'removed' if rel not in fb else 'changed'
        low = rel.lower()
        if low.endswith('.dim'):
            item = {'name': _object(rel), 'status': status}
            if status == 'changed':
                item.update(compare_dim(os.path.join(a, rel), os.path.join(b, rel)))
            out['dimensions'].append(item)
        elif low.endswith('.cub') and '/' not in rel:
            out['cubes'].append({'name': rel[:-4], 'status': status, **cubes.get(rel, {})})
        elif status == 'changed' or objects.kind_of(rel)['kind'] != 'other':  # views, processes ... only in A or B too
            t = _text_item(rel, status, os.path.join(a, rel), os.path.join(b, rel))
            if t:
                out['texts'].append(t)
    ca, cb = (os.path.join(os.path.dirname(os.path.abspath(d)), 'tm1s.cfg') for d in (a, b))
    if os.path.isfile(ca) and os.path.isfile(cb) and not filecmp.cmp(ca, cb, shallow=False):
        t = _text_item('../tm1s.cfg', 'changed', ca, cb)
        if t:
            out['texts'].append(t)
    log('done')
    return out


if __name__ == '__main__':
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    # ASCII: text cells such as password hashes hold bytes that are no UTF-8
    json.dump(compare(sys.argv[1], sys.argv[2]), sys.stdout, indent=1)
