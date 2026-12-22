"""Read and write TM1 v11 `.dim` files.

Layout (little endian):
  uint16 magic 0x0A8C
  uint32 element count
  uint16 a      flag 101: byte length of the dimension name; flag 0: m, see `Dim.a_raw`
  uint16 flag   101: file ends with the dimension name; 0: no name at the end
  int32  m, m   byte length of the longest element name, twice
  per element:
    uint16 length, name
    int32 m, m, m
    char type   n/c/s, in }ElementAttributes dimensions also a/g/r
    type c only: (int32 child index from 0, double weight)..., int32 -1
  flag 101 only: uint16 length, dimension name

Second layout, seen in one model: instead of `int32 m, m` the header carries
uint16 0xFFFF, uint16 100, int32 m. After the elements follow 0xFE 0xFE, records
(uint16 tag, uint32 count, count times uint16 length + text), 0xEF 0xEF, then the
name as above. Tag 102 holds pairs of old and new element names (a rename history),
tag 103 the text 'true' in empty dimensions. Meaning not checked with a server.
"""
import os
import struct
from array import array
from dataclasses import dataclass, field

MAGIC = 0x0A8C
NAMED = 101


def _dec(b):
    return b.decode('utf-8', 'surrogateescape')


def _enc(s):
    return s.encode('utf-8', 'surrogateescape')


@dataclass
class Element:
    name: str
    type: str
    children: list = field(default_factory=list)  # [(child index, weight)]


@dataclass
class Dim:
    name: str | None  # None: file carries no name (flag 0)
    elements: list
    a_raw: int = 0  # header field `a` of an unnamed file, kept as read; equals m in all 65 seen
    records: list | None = None  # second layout only: [(tag, [texts])]


def read(b):
    magic, n, a, flag, m1, m2 = struct.unpack_from('<HIHHii', b, 0)
    second = struct.unpack_from('<HH', b, 10) == (0xFFFF, 100)
    if second:
        m1 = m2 = struct.unpack_from('<i', b, 14)[0]
    if magic != MAGIC or flag not in (0, NAMED) or m1 != m2:
        raise ValueError(f'unknown .dim header: magic={magic:#x} flag={flag} m={m1},{m2}')
    o = 18
    elements = []
    short, widths, child = struct.Struct('<H').unpack_from, struct.Struct('<iii').unpack_from, struct.Struct('<id').unpack_from
    end_mark = struct.pack('<i', -1)
    want = (m1, m1, m1)
    for _ in range(n):  # inline: dimensions can hold hundreds of thousands of elements
        (l,) = short(b, o); o += 2
        name = b[o:o + l].decode('utf-8', 'surrogateescape'); o += l
        if widths(b, o) != want:
            raise ValueError(f'element {name!r}: width fields differ from header')
        o += 12
        t = chr(b[o]); o += 1
        kids = []
        if t == 'c':
            while b[o:o + 4] != end_mark:
                kids.append(child(b, o)); o += 12
            o += 4
        elif t not in 'nsagr':
            raise ValueError(f'element {name!r}: unknown type {t!r}')
        elements.append(Element(name, t, kids))
    records = None
    if second:
        if b[o:o + 2] != b'\xfe\xfe':
            raise ValueError(f'no record start at {o}')
        o += 2
        records = []
        while b[o:o + 2] != b'\xef\xef':
            tag, count = struct.unpack_from('<HI', b, o); o += 6
            texts = []
            for _ in range(count):
                (l,) = struct.unpack_from('<H', b, o); o += 2
                texts.append(_dec(b[o:o + l])); o += l
            records.append((tag, texts))
        o += 2
    name = None
    if flag == NAMED:
        (l,) = struct.unpack_from('<H', b, o); o += 2
        name = _dec(b[o:o + l]); o += l
        if l != a:
            raise ValueError('name length differs from header')
    if o != len(b):
        raise ValueError(f'{len(b) - o} unread bytes at end')
    return Dim(name, elements, 0 if flag == NAMED else a, records)


def load(path):
    with open(path, 'rb') as f:
        return read(f.read())


def _raw(path):
    with open(path, 'rb') as f:
        return f.read()


def _start(b):
    """(element count, m, offset of the first element) of file bytes."""
    _, n, _, _, m, _ = struct.unpack_from('<HIHHii', b, 0)
    if struct.unpack_from('<HH', b, 10) == (0xFFFF, 100):
        m = struct.unpack_from('<i', b, 14)[0]
    return n, m, 18


def second_layout(path):
    with open(path, 'rb') as f:
        return struct.unpack_from('<HH', f.read(14).ljust(14, b'\0'), 10) == (0xFFFF, 100)


def _kids_end(b, o, end_mark=struct.pack('<i', -1)):
    """Offset of the -1 that ends the children starting at o; a truncated file raises."""
    e = b.find(end_mark, o)
    while e >= 0 and (e - o) % 12:  # -1 inside a weight: only a child index at a 12-byte step ends the list
        e = b.find(end_mark, e + 1)
    if e < 0:
        raise ValueError('.dim ends inside a list of children')
    return e


def entries(path):
    """Yield (name, type, number of children) of a .dim in file order without building the
    dimension: memory stays at the file's bytes, also for millions of elements."""
    b = _raw(path)
    n, _, o = _start(b)
    short = struct.Struct('<H').unpack_from
    for _ in range(n):
        (l,) = short(b, o)
        name = b[o + 2:o + 2 + l].decode('utf-8', 'surrogateescape')
        o += 2 + l + 12
        t = chr(b[o]); o += 1
        k = 0
        if t == 'c':
            e = _kids_end(b, o)
            k, o = (e - o) // 12, e + 4
        yield name, t, k


def children(path, name=None):
    """[(name, type, number of children, weight)] of the direct children of one element, in
    the order of the .dim; with name None the elements no element has as child (the top),
    weight 1. Without building the dimension: two passes over the names, so memory stays at
    the file's bytes and the child positions. Raises KeyError for a name not in the file."""
    b = _raw(path)
    n, _, o = _start(b)
    short = struct.Struct('<H').unpack_from
    want, kids, below = None if name is None else _enc(name), None, set()
    for _ in range(n):
        (l,) = short(b, o)
        hit = b[o + 2:o + 2 + l] == want
        o += 2 + l + 12
        t = b[o]; o += 1
        if t == 0x63:  # 'c'
            e = _kids_end(b, o)
            if hit:
                kids = struct.unpack_from('<' + 'id' * ((e - o) // 12), b, o)
            elif want is None:
                below.update(struct.unpack_from('<' + 'i8x' * ((e - o) // 12), b, o))
            o = e + 4
        if hit:
            break
    else:
        if want is not None:
            raise KeyError(f'not in {path}: {name}')
    del b
    if want is None:
        return [(m, t, k, 1.0) for i, (m, t, k) in enumerate(entries(path)) if i not in below]
    at = {i: w for i, w in zip(kids[::2], kids[1::2])} if kids else {}
    found = {i: (m, t, k) for i, (m, t, k) in enumerate(entries(path)) if i in at}
    return [(*found[i], at[i]) for i in kids[::2]] if kids else []


def rewrite(path, mapping=None, gone=()):
    """Rename ({old: new}) and delete elements of a .dim in place, as read, change and
    write would, but without building the dimension: unchanged runs of elements are
    copied as bytes. Deleting renumbers the children, which are positions. gone is
    names or a test on name bytes (for millions of names). Returns True if the file changed."""
    mapping = dict(mapping or {})
    if callable(gone):
        is_gone, any_gone = gone, True
    else:
        is_gone, any_gone = {_enc(g) for g in gone}.__contains__, bool(gone)
    b = _raw(path)
    n, m, o = _start(b)
    if struct.unpack_from('<HH', b, 10) == (0xFFFF, 100):  # rename history in records: the full reader
        d = read(b)
        gone = {e.name for e in d.elements if is_gone(_enc(e.name))}
        hit = any(e.name in mapping or e.name in gone for e in d.elements) or any(
            t in mapping for _, ts in d.records for t in ts)
        if not hit:
            return False
        for e in d.elements:
            e.name = mapping.get(e.name, e.name)
        d.records = [(tag, [mapping.get(t, t) for t in ts]) for tag, ts in d.records]
        delete_elements(d, gone)
        with open(path, 'wb') as f:
            f.write(write(d))
        return True
    short, end_mark = struct.Struct('<H').unpack_from, struct.pack('<i', -1)
    enc_map = {_enc(k): _enc(v) for k, v in mapping.items()}
    if not any_gone and len(enc_map) <= 64 and all(len(k) < m and len(v) <= m and b'\0' not in k for k, v in enc_map.items()):
        # renames that keep the longest name: each entry found by search (see has), nothing else read.
        # An element of length m stays, so m stays.
        widths = struct.pack('<iii', m, m, m)
        hits = sorted((q, k) for k in enc_map for q in [b.find(struct.pack('<H', len(k)) + k + widths, 18)] if q >= 0)
        if not hits:
            return False
        with open(path + '.tmp', 'wb') as f:
            last = 0
            for q, k in hits:
                f.write(b[last:q])
                f.write(struct.pack('<H', len(enc_map[k])) + enc_map[k])
                last = q + 2 + len(k)
            f.write(b[last:])
        os.replace(path + '.tmp', path)
        return True
    starts, new_index = array('q'), array('i')  # per element: offset in b, position after deleting or -1
    kids_at = array('q')  # per element: offset of its children, -1 without
    changed, longest, kept = False, 0, 0
    for _ in range(n):
        starts.append(o)
        (l,) = short(b, o)
        nb = b[o + 2:o + 2 + l]
        if is_gone(nb):
            new_index.append(-1)
            changed = True
        else:
            new_index.append(kept)
            kept += 1
            if nb in enc_map:
                nb = enc_map[nb]
                changed = True
            longest = max(longest, len(nb))
        o += 2 + l + 12
        t = b[o]; o += 1
        if t == 0x63:  # 'c'
            kids_at.append(o)
            o = _kids_end(b, o) + 4
        else:
            kids_at.append(-1)
    if not changed:
        return False
    starts.append(o)  # the end of the elements: what follows (the name) stays as it is
    widths = struct.pack('<iii', longest, longest, longest)
    renumber = any_gone
    head = bytearray(b[:18])
    struct.pack_into('<I', head, 2, kept)  # field a stays as read, as write keeps it
    struct.pack_into('<ii', head, 10, longest, longest)
    tmp = open(path + '.tmp', 'wb')
    tmp.write(head)
    out, run = tmp.write, None  # run: start offset of elements copied unchanged
    for i in range(n):
        s, e = starts[i], starts[i + 1]
        if new_index[i] < 0:
            same = False
        else:
            (l,) = short(b, s)
            same = longest == m and b[s + 2:s + 2 + l] not in enc_map and (kids_at[i] < 0 or not renumber)
        if same:
            if run is None:
                run = s
            continue
        if run is not None:
            out(b[run:s])
            run = None
        if new_index[i] < 0:
            continue
        nb = b[s + 2:s + 2 + l]
        nb = enc_map.get(nb, nb)
        k = kids_at[i]
        piece = struct.pack('<H', len(nb)) + nb + widths + b[s + 2 + l + 12:s + 2 + l + 13]
        if k >= 0:
            count = (e - 4 - k) // 12
            raw = struct.unpack_from('<' + 'id' * count, b, k)
            kids = [(new_index[raw[j]], raw[j + 1]) for j in range(0, len(raw), 2) if new_index[raw[j]] >= 0] if renumber \
                else list(zip(raw[0::2], raw[1::2]))
            piece += b''.join(struct.pack('<id', x, w) for x, w in kids) + end_mark
        out(piece)
    if run is not None:
        out(b[run:starts[n]])
    out(b[starts[n]:])
    tmp.close()
    os.replace(path + '.tmp', path)
    return True


def kept_mask(path, names):
    """bytearray with 1 at the position of every element that keep_elements keeps: the
    names, all below them and every parent above any of these, in this file's hierarchy.
    Children and parents are held as arrays of positions, not as elements. Raises KeyError
    for names that are not in the file."""
    b = _raw(path)
    n, _, o = _start(b)
    short = struct.Struct('<H').unpack_from
    wanted = {_enc(x): x for x in names}
    start, kids, todo = array('q', [0]), array('i'), []  # children of position i: kids[start[i]:start[i + 1]]
    for i in range(n):
        (l,) = short(b, o)
        if b[o + 2:o + 2 + l] in wanted:
            todo.append(i)
            wanted.pop(b[o + 2:o + 2 + l])
        o += 2 + l + 12
        t = b[o]; o += 1
        if t == 0x63:  # 'c'
            e = _kids_end(b, o)
            kids.extend(struct.unpack_from('<' + 'i8x' * ((e - o) // 12), b, o))
            o = e + 4
        start.append(len(kids))
    del b
    if wanted:
        raise KeyError(f'not in {path}: {sorted(wanted.values())[:5]}')
    keep = bytearray(n)
    while todo:  # down
        i = todo.pop()
        if not keep[i]:
            keep[i] = 1
            todo.extend(kids[start[i]:start[i + 1]])
    # up, so the totals of what stays stay: parents as arrays, counted, then filled
    count = array('i', bytes(4 * (n + 1)))
    for k in kids:
        count[k + 1] += 1
    for i in range(n):
        count[i + 1] += count[i]
    parents, fill = array('i', bytes(4 * len(kids))), array('i', count)
    for p in range(n):
        for k in kids[start[p]:start[p + 1]]:
            parents[fill[k]] = p
            fill[k] += 1
    del kids, start, fill
    todo = [i for i in range(n) if keep[i]]
    while todo:
        i = todo.pop()
        for p in parents[count[i]:count[i + 1]]:
            if not keep[p]:
                keep[p] = 1
                todo.append(p)
    return keep


def has(path, names):
    """The names that are elements of the .dim, compared exactly. Searches each entry
    (length, name, width fields) in the bytes instead of reading every element:
    names hold no NUL byte, the width fields do, so a hit is always a whole entry."""
    names = set(names)
    if len(names) > 32:  # one pass over all entries beats a search per name
        return {n for n, _, _ in entries(path) if n in names}
    b = _raw(path)
    _, m, _ = _start(b)
    widths = struct.pack('<iii', m, m, m)
    out = set()
    for name in names:
        nb = _enc(name)
        if b'\0' in nb or len(nb) > 0xFFFF:
            continue
        if b.find(struct.pack('<H', len(nb)) + nb + widths, 18) >= 0:
            out.add(name)
    return out


def types(path):
    """{type: count} of a .dim. Counts the width fields plus type byte that end every
    entry name; falls back to reading every element if a name happens to hold them."""
    b = _raw(path)
    n, m, _ = _start(b)
    widths = struct.pack('<iii', m, m, m)
    out = {t: b.count(widths + t.encode()) for t in 'ncsagr'}
    out = {t: k for t, k in out.items() if k}
    if sum(out.values()) == n:
        return out
    out = {}
    for _, t, _ in entries(path):
        out[t] = out.get(t, 0) + 1
    return out


def write(d):
    names = [_enc(e.name) for e in d.elements]
    m = max(map(len, names), default=0)
    dn = None if d.name is None else _enc(d.name)
    head = struct.pack('<HIHH', MAGIC, len(names), d.a_raw if dn is None else len(dn), 0 if dn is None else NAMED)
    out = [head + (struct.pack('<ii', m, m) if d.records is None else struct.pack('<HHi', 0xFFFF, 100, m))]
    for e, nb in zip(d.elements, names):
        out.append(struct.pack('<H', len(nb)) + nb + struct.pack('<iii', m, m, m) + e.type.encode('latin1'))
        if e.type == 'c':
            out += [struct.pack('<id', k, w) for k, w in e.children]
            out.append(struct.pack('<i', -1))
    if d.records is not None:
        out.append(b'\xfe\xfe')
        for tag, texts in d.records:
            out.append(struct.pack('<HI', tag, len(texts)))
            out += [struct.pack('<H', len(tb)) + tb for tb in map(_enc, texts)]
        out.append(b'\xef\xef')
    if dn is not None:
        out.append(struct.pack('<H', len(dn)) + dn)
    return b''.join(out)


def delete_elements(d, names):
    """Remove elements; child indexes are positions, so the remaining ones are renumbered."""
    names = set(names)
    new = {}
    for i, e in enumerate(d.elements):
        if e.name not in names:
            new[i] = len(new)
    d.elements = [e for e in d.elements if e.name not in names]
    for e in d.elements:
        e.children = [(new[k], w) for k, w in e.children if k in new]
