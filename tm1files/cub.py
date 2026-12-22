"""Read and write TM1 v11 `.cub` files.

Layout (little endian):
  uint16 magic 0x0640
  per dimension: uint32 length, name, uint32 count; end: uint32 0
  uint16 per dimension: storage order (1-based dimension numbers)
  element tables, one per dimension: (uint32 length, name, uint32 index)..., uint32 0
    an empty table ends the list of tables, so only trailing tables can be empty:
    their single uint32 0 is the end of the list (empty cube: one single uint32 0;
    one model: attribute cubes whose attribute table is empty)
  cells, sorted, prefix compressed:
    uint16 k       first coordinate position (1-based) that this record carries;
                   positions before k repeat the previous cell
    uint32 index   for each position k..number of dimensions
    8 bytes value  double, or TEXT followed by uint32 length and text
  uint16 0xFFFF
  uint16 101, uint32 length, cube name, uint16 length + 6, 0xFE 0xFE
    (missing in some files: the file then ends after 0xFFFF)
  The cell records are parsed inline in _cells_from, count, checkpoints, _drop and
  rewrite_numbers, because a call per record costs the speed: change them together.

Older layout, magic 0x0578 (control cubes not saved since an older version, in one model;
IBM samples): the same, but every name length is uint16, and the end carries
uint16 101, uint16 length, name, uint16 length + 4. Text cell lengths: see LENGTH.
"""
import hashlib
import os
import struct
from array import array
from dataclasses import dataclass
from itertools import starmap

MAGIC = 0x0640
OLD = 0x0578
LENGTH = {MAGIC: 'I', OLD: 'H'}  # struct code of a name length per magic
TEXT = bytes.fromhex('fffffffffffffeff')
progress = None  # set by run.run while a run lasts: progress(file name, bytes read, file size) at every piece read


def _dec(b):
    return b.decode('utf-8', 'surrogateescape')


def _enc(s):
    return s.encode('utf-8', 'surrogateescape')


@dataclass
class Cube:
    name: str | None  # None: file carries no name at the end
    dims: list    # [(dimension name, count)]
    order: list   # storage order, 1-based dimension numbers
    tables: list  # per stored table: [(element name, index)]
    cells: list   # [(coordinates in storage order, float or str)]
    magic: int = MAGIC


def _head(b, tail=None):
    """(cube without cells, offset of the first cell record) of file bytes or their start;
    tail: the end of the file, when b is only its start."""
    (magic,) = struct.unpack_from('<H', b, 0)
    if magic not in LENGTH:
        raise ValueError(f'unknown .cub magic {magic:#x}')
    length = struct.Struct('<' + LENGTH[magic])
    lw = length.size
    number = struct.Struct('<I')

    def names(o):  # [(name, number)] up to a length 0, and the offset after it; inline: element tables are long
        out = []
        unpack_length, unpack_number = length.unpack_from, number.unpack_from
        while True:
            (l,) = unpack_length(b, o); o += lw
            if l == 0:
                return out, o
            name = b[o:o + l].decode('utf-8', 'surrogateescape'); o += l
            out.append((name, unpack_number(b, o)[0])); o += 4

    dims, o = names(2)
    nd = len(dims)
    order = list(struct.unpack_from(f'<{nd}H', b, o)); o += 2 * nd
    tables = []
    while True:
        t, o = names(o)
        if not t:
            break
        tables.append(t)
    if len(tables) > nd:
        raise ValueError(f'{len(tables)} element tables for {nd} dimensions')
    tables += [[] for _ in range(nd - len(tables))]  # trailing empty tables are not stored
    return Cube(_tail_name(b if tail is None else tail, lw), dims, order, tables, None, magic), o


def _cells(b, o, c, end):
    """Yield (coordinates, value) from offset o; end[0] is set to the offset after 0xFFFF."""
    nd = len(c.dims)
    ln = '<' + LENGTH[c.magic]
    lw = struct.calcsize(ln)
    fmts = [struct.Struct(f'<{nd - k}I') for k in range(nd)]
    cur = [0] * nd
    while True:
        (k,) = struct.unpack_from('<H', b, o); o += 2
        if k == 0xFFFF:
            end[0] = o
            return
        if not 1 <= k <= nd:
            raise ValueError(f'cell prefix {k} at offset {o - 2}')
        cur[k - 1:] = fmts[k - 1].unpack_from(b, o); o += 4 * (nd - k + 1)
        raw = b[o:o + 8]; o += 8
        if raw == TEXT:
            (l,) = struct.unpack_from(ln, b, o); o += lw
            v = _dec(b[o:o + l]); o += l
        else:
            (v,) = struct.unpack('<d', raw)
        yield tuple(cur), v


_OFFSETS = {}  # (path, inode, size, mtime) -> (what _walk found, hash of the bytes it walked): steps ask for the same cube many times


def _digest(f, o, chunk):
    """Hash of the first o bytes: what _walk found depends on them only."""
    f.seek(0)
    h = hashlib.blake2b()
    while o > 0:
        b = f.read(min(chunk, o))
        if not b:
            break
        h.update(b)
        o -= len(b)
    return h.digest()


def _offset(f, chunk=1 << 23, visit=None, spans=False):
    """(magic, number of dimensions, offset of the first cell record) of an open file, see _walk;
    with spans also [(start, end)] of every stored element table, end at its closing length 0."""
    if visit is not None:
        return _walk(f, chunk, visit)[:3]
    st = os.fstat(f.fileno())
    k = (f.name, st.st_ino, st.st_size, st.st_mtime_ns)
    # the key alone can match another file: a run gives changed files their source mtime back,
    # a freed inode comes back. Hashing the walked bytes is far cheaper than walking them again
    if k not in _OFFSETS or _digest(f, _OFFSETS[k][0][2], chunk) != _OFFSETS[k][1]:
        if len(_OFFSETS) > 4096:
            _OFFSETS.clear()
        found = _walk(f, chunk)
        _OFFSETS[k] = found, _digest(f, found[2], chunk)
    found = _OFFSETS[k][0]
    return found if spans else found[:3]


def _walk(f, chunk=1 << 23, visit=None):
    """(magic, number of dimensions, offset of the first cell record, table spans) of an open
    file, stepping over the element tables in pieces without decoding a name.
    visit(table number, name bytes, index) sees every entry of the element tables."""
    f.seek(0)
    buf, base, o = f.read(chunk), 0, 2
    (magic,) = struct.unpack_from('<H', buf, 0)
    if magic not in LENGTH:
        raise ValueError(f'unknown .cub magic {magic:#x}')
    unpack, lw = struct.Struct('<' + LENGTH[magic]).unpack_from, struct.calcsize('<' + LENGTH[magic])
    number = struct.Struct('<I').unpack_from

    def fill(o, need):  # o may lie beyond the piece: a long name was skipped over its end
        nonlocal buf, base
        if o + need <= len(buf):
            return o
        f.seek(base + o)
        more = f.read(max(chunk, need))
        if len(more) < need:
            raise ValueError('cube file ends inside its element tables')
        buf, base = more, base + o
        return 0

    def entries(o, table=None):  # number of entries up to a length 0, and the offset after it
        k = 0
        while True:
            o = fill(o, lw)
            (l,) = unpack(buf, o)
            if l == 0:
                end.append(base + o)
                return k, o + lw
            if table is not None:
                o = fill(o, lw + l + 4)
                visit(table, buf[o + lw:o + lw + l], number(buf, o + lw + l)[0])
            o += lw + l + 4
            k += 1

    end = []
    nd, o = entries(o)
    o += 2 * nd  # storage order
    spans = []
    for table in range(nd + 1):
        o = fill(o, 0)
        start = base + o
        k, o = entries(o, table if visit else None)
        if not k:
            return magic, nd, base + o, spans
        spans.append((start, end[-1]))
    raise ValueError(f'more than {nd} element tables')


def _head_file(f, chunk=1 << 23):
    """(cube without cells, offset of the first cell) read from an open file: exactly
    header and element tables, the name from the last 64 KB. Neither memory nor address
    space depend on the number of cells."""
    size = os.fstat(f.fileno()).st_size
    f.seek(max(0, size - (64 << 10)))
    tail = f.read()
    o = _offset(f, chunk)[2]
    f.seek(0)
    start = f.read(o)
    return _head(start, start if len(start) == size else tail)


def table_names(path, visit):
    """Call visit(table number in storage order, name, index) for every entry of the element
    tables, keeping none of them: for cubes over dimensions with millions of elements."""
    with open(path, 'rb') as f:
        _offset(f, visit=lambda t, nb, i: visit(t, _dec(nb), i))


def read_head(path):
    """The cube without its cells (cells = None): header and element tables from the start
    of the file, the name from its end. Works for cubes far larger than memory."""
    with open(path, 'rb') as f:
        return _head_file(f)[0]


def read_dims(path):
    """[(dimension, element count)] of a cube file, in storage order, from its first bytes:
    for picking the cubes a change touches without reading their element tables."""
    with open(path, 'rb') as f:
        n = 4096
        while True:
            f.seek(0)
            b = f.read(n)
            try:
                (magic,) = struct.unpack_from('<H', b, 0)
                if magic not in LENGTH:
                    raise ValueError(f'unknown .cub magic {magic:#x}')
                length = struct.Struct('<' + LENGTH[magic])
                o, dims = 2, []
                while True:
                    (l,) = length.unpack_from(b, o); o += length.size
                    if l == 0:
                        return dims
                    if o + l + 4 > len(b):
                        raise struct.error
                    dims.append((_dec(b[o:o + l]), struct.unpack_from('<I', b, o + l)[0])); o += l + 4
            except struct.error:
                if len(b) < n:
                    raise
                n *= 4


def scan(path, cell):
    """The cube without its cells; calls cell(coords, value) for every cell, read in
    chunks, so memory does not depend on the cube size."""
    head = []
    for co, v in cells(path, head=head):
        cell(co, v)
    return head[0]


def cells(path, chunk=1 << 23, head=None, start=None):
    """Yield (coordinates, value) of every cell, read in chunks instead of mapped: two
    cubes of more than a GB each can be read side by side within a small address space.
    head: a list that gets the cube without cells, read once with the cells.
    start: (offset, coordinates of the cell before) from checkpoints: begin there."""
    with open(path, 'rb') as f:
        chunk = min(chunk, os.fstat(f.fileno()).st_size + 1)  # Windows pays for every 8 MB buffer, even on a small file
        if head is not None:
            c, o = _head_file(f, chunk)
            head.append(c)
            magic, nd = c.magic, len(c.dims)
        else:  # the cells need neither names nor tables: millions of entries stay undecoded
            magic, nd, o = _offset(f, chunk)
        cur = None
        if start is not None:
            o, cur = start
        yield from _cells_from(f, path, magic, nd, o, chunk, cur)


def checkpoints(path, every=10_000_000, chunk=1 << 23):
    """[(offset, coordinates of the cell before)] of the first record and of one record about
    every `every` cells: places where cells(path, start=...) can begin, so several processes
    can read parts of one cube. As fast as count: per record only the prefix and the offset of
    the last record per prefix are kept; the coordinates are rebuilt from those records only
    at the places returned."""
    with open(path, 'rb') as f:
        magic, nd, o = _offset(f, chunk)
        ln = struct.Struct('<' + LENGTH[magic])
        prefix, length, lw = struct.Struct('<H').unpack_from, ln.unpack_from, ln.size
        skip = [2 + 4 * (nd - k) for k in range(nd)]
        last = [-1] * (nd + 1)  # file offset of the last record per prefix k
        out, places = [], []
        f.seek(o)
        buf, p, n, base = f.read(chunk), 0, 0, o
        while True:
            try:
                (k,) = prefix(buf, p)
                if k == 0xFFFF:
                    break
                if not 1 <= k <= nd:
                    raise ValueError(f'cell prefix {k} at offset {base + p}')
                q = p + skip[k - 1]
                if buf.startswith(TEXT, q):
                    q += 8 + lw + length(buf, q + 8)[0]
                else:
                    q += 8
                if q > len(buf):
                    raise struct.error
            except struct.error:
                more = f.read(chunk)
                if not more:
                    raise ValueError(f'{path}: cells end without 0xFFFF')
                base += p
                buf, p = buf[p:] + more, 0
                continue
            if not n % every:
                places.append((base + p, list(last)))
            last[k] = base + p
            p = q
            n += 1
        one = struct.Struct('<I').unpack_from
        for at, seen in places:  # position j comes from the latest record whose prefix is at most j + 1
            cur = []
            for j in range(nd):
                r, k = max((seen[k], k) for k in range(1, j + 2))
                if r < 0:
                    cur.append(0)
                    continue
                f.seek(r + 2 + 4 * (j - (k - 1)))
                cur.append(one(f.read(4))[0])
            out.append((at, tuple(cur)))
        return out


def count(path, chunk=1 << 23, tick=None):
    """Number of cells, as len(list(cells(path))) but without unpacking them: per cell only
    the prefix and, for a text, its length are read. tick(n) gets the count after each piece."""
    with open(path, 'rb') as f:
        magic, nd, o = _offset(f, chunk)
        ln = struct.Struct('<' + LENGTH[magic])
        prefix, length, lw = struct.Struct('<H').unpack_from, ln.unpack_from, ln.size
        skip = [2 + 4 * (nd - k) for k in range(nd)]  # bytes up to the value when the record carries positions k+1..nd
        f.seek(o)
        buf, p, n = f.read(chunk), 0, 0
        while True:
            try:  # a record cut by the end of the piece raises struct.error: read on and count it again
                (k,) = prefix(buf, p)
                if k == 0xFFFF:
                    return n
                if not 1 <= k <= nd:
                    raise ValueError(f'cell prefix {k} at offset {o + p}')
                q = p + skip[k - 1]
                if buf.startswith(TEXT, q):
                    q += 8 + lw + length(buf, q + 8)[0]
                else:
                    q += 8
                if q > len(buf):
                    raise struct.error
            except struct.error:
                more = f.read(chunk)
                if not more:
                    raise ValueError(f'{path}: cells end without 0xFFFF')
                o += p
                buf, p = buf[p:] + more, 0
                if tick:
                    tick(n)
                continue
            p = q
            n += 1


def texts(path, chunk=1 << 23):
    """Yield the text cell values as one set per piece read, cut out at their mark TEXT
    instead of parsing every cell (241 million text cells: 97 s instead of minutes). A stored
    number is never that NaN pattern. Sets per piece: 4 million distinct texts of one cube
    held at once took 3 GB."""
    with open(path, 'rb') as f:
        magic, _, o = _offset(f, chunk)
        ln = struct.Struct('<' + LENGTH[magic])
        f.seek(o)
        buf = b''
        while True:
            piece = f.read(chunk)
            buf += piece
            i = j = 0
            out = set()
            while (j := buf.find(TEXT, i)) >= 0:
                s = j + len(TEXT) + ln.size
                if s > len(buf) or s + ln.unpack_from(buf, s - ln.size)[0] > len(buf):
                    break  # runs on into the next piece
                e = s + ln.unpack_from(buf, s - ln.size)[0]
                out.add(_dec(buf[s:e]))
                i = e
            yield out
            if not piece:
                return
            buf = buf[j:] if j >= 0 else buf[max(i, len(buf) - len(TEXT) + 1):]


def _tick(f, path):
    if progress:
        progress(os.path.basename(path), f.tell(), os.fstat(f.fileno()).st_size)


def _cells_from(f, path, magic, nd, o, chunk=1 << 20, cur=None):
    """Yield the cells of an open cube file from offset o; cur: coordinates of the cell before."""
    ln = '<' + LENGTH[magic]
    lw = struct.calcsize(ln)
    # bound once: the module functions look the format up for every cell
    prefix, length, double = struct.Struct('<H').unpack_from, struct.Struct(ln).unpack_from, struct.Struct('<d').unpack_from
    fmts = [(struct.Struct(f'<{nd - k}I').unpack_from, 4 * (nd - k)) for k in range(nd)]
    cur = cur or (0,) * nd
    f.seek(o)
    buf, p = f.read(chunk), 0
    _tick(f, path)
    while True:
        try:  # a record cut by the end of the chunk raises struct.error: read on and parse it again
            (k,) = prefix(buf, p)
            if k == 0xFFFF:
                return
            if not 1 <= k <= nd:
                raise ValueError(f'cell prefix {k} at offset {o + p}')
            unpack, size = fmts[k - 1]
            part = unpack(buf, p + 2)
            q = p + 2 + size
            if buf.startswith(TEXT, q):
                (l,) = length(buf, q + 8); q += 8 + lw
                if q + l > len(buf):
                    raise struct.error
                v = _dec(buf[q:q + l]); q += l
            else:
                (v,) = double(buf, q); q += 8  # fewer than 8 bytes left, also of a cut-off TEXT: struct.error
        except struct.error:
            more = f.read(chunk)
            _tick(f, path)
            if not more:
                raise ValueError(f'{path}: cells end without 0xFFFF')
            o += p
            buf, p = buf[p:] + more, 0
            continue
        cur = cur[:k - 1] + part
        p = q
        yield cur, v


def read(b):
    c, o = _head(b)
    end = [None]
    c.cells = list(_cells(b, o, c, end))
    o = end[0]
    if o == len(b):
        if c.name is not None:
            raise ValueError('cube name found at the end, but no room for it')
        return c
    lw = struct.calcsize('<' + LENGTH[c.magic])
    (tag,) = struct.unpack_from('<H', b, o)
    (l,) = struct.unpack_from('<' + LENGTH[c.magic], b, o + 2)
    size, mark = struct.unpack_from('<H2s', b, o + 2 + lw + l)
    if tag != 101 or size != l + 2 + lw or mark != b'\xfe\xfe' or o + 2 + lw + l + 4 != len(b) or c.name is None:
        raise ValueError(f'unknown .cub end: tag={tag} size={size} rest={len(b) - o}')
    return c


def _tail_name(b, lw):
    """The name at the end of the file, None if the file ends after the cells."""
    if len(b) < 10 or b[-2:] != b'\xfe\xfe':
        return None
    (size,) = struct.unpack_from('<H', b, len(b) - 4)
    l = size - 2 - lw
    start = len(b) - 4 - l - lw - 2
    if l < 0 or start < 2:
        return None
    (tag,) = struct.unpack_from('<H', b, start)
    if tag != 101 or struct.unpack_from('<' + {4: 'I', 2: 'H'}[lw], b, start + 2)[0] != l:
        return None
    return _dec(b[len(b) - 4 - l:len(b) - 4])


def _encode_head(c):
    out = bytearray(struct.pack('<H', c.magic))
    ln = '<' + LENGTH[c.magic]

    def named(name, v):
        nb = _enc(name)
        out.extend(struct.pack(ln, len(nb)) + nb + struct.pack('<I', v))

    for name, count in c.dims:
        named(name, count)
    out += struct.pack(ln, 0)
    out += struct.pack(f'<{len(c.dims)}H', *c.order)
    stored = list(c.tables)
    while stored and not stored[-1]:
        stored.pop()
    if any(not t for t in stored):  # an empty table would end the list of tables early
        raise ValueError(f'cube {c.name}: only trailing element tables can be empty')
    for t in stored:
        for name, idx in t:
            named(name, idx)
        out += struct.pack(ln, 0)
    out += struct.pack(ln, 0)
    return out


def _encode_cells(cells, c, sink, chunk=8 << 20):
    """Encode cells and the closing 0xFFFF into sink(bytes), in chunks of about `chunk` bytes."""
    nd = len(c.dims)
    ln = '<' + LENGTH[c.magic]
    heads = [struct.Struct(f'<H{nd - k}I') for k in range(nd)]
    double = struct.Struct('<d')
    out = bytearray()
    prev = None
    for coords, v in cells:
        k = 0  # number of leading coordinates equal to the previous cell
        if prev is not None:
            while k < nd - 1 and coords[k] == prev[k]:
                k += 1
        out += heads[k].pack(k + 1, *coords[k:])
        if isinstance(v, str):
            vb = _enc(v)
            out += TEXT + struct.pack(ln, len(vb)) + vb
        else:
            out += double.pack(v)
        prev = coords
        if len(out) > chunk:
            sink(bytes(out))
            out.clear()
    out += struct.pack('<H', 0xFFFF)
    sink(bytes(out))


def _encode_tail(c):
    if c.name is None:
        return b''
    ln = '<' + LENGTH[c.magic]
    nb = _enc(c.name)
    return struct.pack('<H', 101) + struct.pack(ln, len(nb)) + nb + struct.pack('<H', len(nb) + 2 + struct.calcsize(ln)) + b'\xfe\xfe'


def write(c):
    out = _encode_head(c)  # one buffer: no object per cell, large cubes fit
    _encode_cells(c.cells or [], c, out.extend, chunk=1 << 62)
    return bytes(out + _encode_tail(c))


def _locate(head, start, end, names, lw):
    """[(offset of the entry, name)] of the entries in head[start:end] whose name, or the part
    after a hierarchy's TAB, is one of the names, found by byte search; None if that search
    cannot be trusted (2-byte lengths, a name with a NUL or shorter than 4 bytes, too many
    names). A length below 2**24 ends in a NUL byte and names hold none, so a length
    followed by a name of 4 bytes or more is always the start of an entry; a shorter one
    may be the index of the entry before and the length of the next ('A' after index 1
    and before a name of 65 bytes). A name after a TAB starts right after the last NUL."""
    if lw != 4 or len(names) > 64 or any(b'\0' in n or len(n) < 4 for n in names):
        return None
    out = []
    for n in names:
        whole = struct.pack('<I', len(n)) + n
        q = head.find(whole, start, end)
        while q >= 0:
            out.append((q, n))
            q = head.find(whole, q + 1, end)
        tab = b'\t' + n
        q = head.find(tab, start, end)
        while q >= 0:
            s = head.rfind(b'\0', start, q) - 3
            if s >= start and struct.unpack_from('<I', head, s)[0] == q + len(tab) - (s + 4):
                out.append((s, n))
            q = head.find(tab, q + 1, end)
    return out


def edit_table(path, dimension, rename=None, gone=()):
    """Rename ({old: new}) and delete entries of one dimension's element table, matched by
    the name after a hierarchy's TAB, as rewrite with a plan on the decoded head would:
    deleted entries go with their cells, higher indexes move down, the element count
    shrinks. Only that table is decoded, the other tables and, when nothing is deleted,
    the cells are copied as bytes. gone is names or a test on name bytes (for millions
    of names). Returns True if the file was written."""
    rename = {_enc(k): _enc(v) for k, v in (rename or {}).items()}
    if callable(gone):
        is_gone, gone = gone, None
    else:
        gone = {_enc(g) for g in gone}
        is_gone = gone.__contains__
    with open(path, 'rb') as f:
        magic, nd, o = _offset(f)
        spans = _offset(f, spans=True)[3]
        f.seek(0)
        head = f.read(o)
        unpack, lw = struct.Struct('<' + LENGTH[magic]).unpack_from, struct.calcsize('<' + LENGTH[magic])
        p, counts, j = 2, [], None  # counts: offset of each dimension's element count
        while True:
            (l,) = unpack(head, p); p += lw
            if l == 0:
                break
            if head[p:p + l] == _enc(dimension):
                j = len(counts)
            counts.append(p + l)
            p += l + 4
        if j is None or j >= len(spans):
            return False  # not over the dimension, or its table is empty: nothing to rename or delete
        start, end = spans[j]
        number = struct.Struct('<I').unpack_from
        found = None if gone is None else _locate(head, start, end, gone | set(rename), lw)  # [(entry offset, name after a TAB)]
        dead, hits = array('i'), {}  # indexes to delete; offsets of the entries to rename
        if found is not None:
            for p, n in found:
                if n in gone:
                    dead.append(number(head, p + lw + unpack(head, p)[0])[0])
                else:
                    hits[p] = n
        else:  # the slow way: every entry
            p = start
            while p < end:
                (l,) = unpack(head, p)
                nb = head[p + lw:p + lw + l]
                n = nb.rsplit(b'\t', 1)[-1] if b'\t' in nb else nb
                if is_gone(n):
                    dead.append(number(head, p + lw + l)[0])
                elif n in rename:
                    hits[p] = n
                p += lw + l + 4
        if not dead and not hits:
            return False
        # new index of each index up to the highest deleted one, -1 if deleted; higher ones move
        # down by gone. A mask and an array: millions of them fit, unlike a set or a dict
        dead_mask = bytearray(max(dead) + 1 if dead else 0)
        for i in dead:
            dead_mask[i] = 1
        new, gone = array('i'), 0
        for i, x in enumerate(dead_mask):
            gone += x
            new.append(-1 if x else i - gone)
        del dead_mask
        pack_length = struct.Struct('<' + LENGTH[magic]).pack

        def renamed(p, n):  # length and name of the entry at p with its new name, hierarchy kept
            (l,) = unpack(head, p)
            nb = head[p + lw:p + lw + l]
            nb = nb[:len(nb) - len(n)] + rename[n]
            return pack_length(len(nb)) + nb
        size = os.fstat(f.fileno()).st_size
        f.seek(max(0, size - (64 << 10)))
        c = Cube(_tail_name(f.read(), lw), [None] * nd, None, None, None, magic)
        view = memoryview(head)
        with open(path + '.tmp', 'wb') as out:  # written as built: head, table and copies would not fit side by side
            top = bytearray(view[:start])
            if gone:
                (count,) = struct.unpack_from('<I', head, counts[j])
                struct.pack_into('<I', top, counts[j], count - gone)
            out.write(top)
            table, last, written = bytearray(), start, 0
            if not gone:  # renames only: the entries between them as bytes
                for p in sorted(hits):
                    out.write(view[last:p])
                    out.write(renamed(p, hits[p]))
                    last = p + lw + unpack(head, p)[0]  # the index stays
                out.write(view[last:end])
                written = 1
            else:  # every index above a deleted one moves down
                pack_index, p = struct.Struct('<I').pack, start
                while p < end:
                    (l,) = unpack(head, p)
                    q = p + lw + l
                    (i,) = number(head, q)
                    x = new[i] if i < len(new) else i - gone
                    if x >= 0:
                        table += renamed(p, hits[p]) if p in hits else view[p:q]
                        table += pack_index(x)
                        if len(table) > 8 << 20:
                            out.write(table)
                            written += len(table)
                            table.clear()
                    p = q + 4
                out.write(table)
                written += len(table)
            emptied = not written and j < len(spans) - 1
            if emptied:
                # every entry gone, so every cell too. The server stores an empty table only as the end
                # of the list, so the tables after it go as well; the server reads such a cube as empty
                # and writes full tables again at its next save (verifier 2026-12-08)
                out.seek(0)
                out.truncate()
                out.write(view[:start])
                out.write(pack_length(0))
            else:
                out.write(view[end:] if written else view[end + lw:])
            del view, head, top, table
            if not gone:  # cells and end as bytes, in pieces
                f.seek(o)
                while piece := f.read(8 << 20):
                    out.write(piece)
                    _tick(f, path)
            elif emptied:
                _encode_cells((), c, out.write)
                out.write(_encode_tail(c))
            else:
                _drop(f, path, magic, nd, o, j, new, gone, out.write)
                out.write(_encode_tail(c))
    os.replace(path + '.tmp', path)
    return True


def _drop(f, path, magic, nd, o, j, new, gone, sink, chunk=1 << 20):
    """Copy the cells from offset o and the closing 0xFFFF into sink(bytes), without the cells
    whose coordinate j is deleted: new[i] is the new index of index i, -1 if deleted; indexes
    beyond new move down by gone. Records stay bytes, only their index at j changes; a record
    after deleted ones gets its head coded anew against the last kept cell. Same bytes as
    decoding and _encode_cells, because a shift that keeps order keeps equal coordinates equal.
    Only coordinates up to j are decoded: cells sort, so a kept cell after deleted ones differs
    from the last kept cell at j or before, and its head starts there. Parses records as
    _cells_from, count and checkpoints do, inline: a call per record would cost the speed.
    Returns the number of deleted cells."""
    lw = struct.calcsize('<' + LENGTH[magic])
    prefix, length = struct.Struct('<H').unpack_from, struct.Struct('<' + LENGTH[magic]).unpack_from
    fmts = [struct.Struct(f'<{j + 1 - k}I').unpack_from for k in range(j + 1)]  # coordinates k..j
    heads = [struct.Struct(f'<H{j + 1 - h}I').pack for h in range(j + 1)]
    sizes = [2 + 4 * (nd - k) for k in range(nd)]
    put = struct.Struct('<I').pack_into
    top = len(new)
    cur = kc = (0,) * (j + 1)  # coordinates up to j of this record and of the last kept one
    dead, gap, first = False, False, True
    dropped = 0
    run = -1  # start of the kept records in buf not yet in out, which go on as they are
    out = bytearray()
    f.seek(o)
    buf, p = b'', 0
    while True:
        more = f.read(chunk)
        _tick(f, path)
        if not more:
            raise ValueError(f'{path}: cells end without 0xFFFF')
        buf, p = buf[p:] + more, 0
        n = len(buf)
        try:  # a record cut by the end of the piece raises struct.error: read on and parse it again
            while True:
                (k,) = prefix(buf, p)
                if k == 0xFFFF:
                    out += buf[run if run >= 0 else p:p + 2]
                    sink(out)
                    return dropped
                if not 1 <= k <= nd:
                    raise ValueError(f'cell prefix {k} at offset {f.tell() - n + p}')
                q = p + sizes[k - 1]
                if buf.startswith(TEXT, q):
                    e = q + 8 + lw + length(buf, q + 8)[0]
                else:
                    e = q + 8
                if e > n:
                    raise struct.error
                carries = k <= j + 1  # the record carries coordinate j
                if carries:
                    cur = cur[:k - 1] + fmts[k - 1](buf, p + 2)
                    i = cur[j]
                    x = new[i] if i < top else i - gone
                    dead = x < 0
                if dead:
                    if run >= 0:
                        out += buf[run:p]
                        run = -1
                    gap = True
                    dropped += 1
                elif first or gap:  # here k <= j + 1: a change at j or before ended the deleted ones
                    h = 0  # number of leading coordinates equal to the last kept cell
                    if not first:
                        while h < j and cur[h] == kc[h]:
                            h += 1
                    out += heads[h](h + 1, *cur[h:j], x)
                    out += buf[p + 2 + 4 * (j + 2 - k):e]  # coordinates after j and the value
                    kc, gap, first = cur, False, False
                elif carries and x != cur[j]:
                    if run >= 0:
                        out += buf[run:p]
                        run = -1
                    out += buf[p:e]
                    put(out, len(out) - (e - p) + 2 + 4 * (j - k + 1), x)
                    kc = cur
                else:
                    if run < 0:
                        run = p
                    kc = cur
                p = e
        except struct.error:
            if run >= 0:
                out += buf[run:p]
                run = 0  # the run goes on at the start of the next buffer
            if len(out) > chunk:
                sink(out)
                out.clear()
            continue


def _copy_head(f, out):
    """Copy header and element tables of the open cube file f to out as bytes; (magic, number
    of dimensions, offset of the first cell, cube without cells carrying the name at the end)."""
    magic, nd, o = _offset(f)
    size = os.fstat(f.fileno()).st_size
    f.seek(max(0, size - (64 << 10)))
    c = Cube(_tail_name(f.read(), struct.calcsize('<' + LENGTH[magic])), [None] * nd, None, None, None, magic)
    _copy(f, out, o)
    return magic, nd, o, c


def _copy(f, out, n):
    """Copy the first n bytes of the open file f to out, in pieces."""
    f.seek(0)
    while n > 0:
        piece = f.read(min(n, 8 << 20))
        out.write(piece)
        n -= len(piece)


def rewrite_cells(path, cell):
    """Change the cells of the cube file at path through cell(coords, value), which gives
    the new (coords, value) or None to drop the cell, in ascending order. Header and
    element tables are copied as bytes, so no name is decoded."""
    with open(path, 'rb') as f, open(path + '.tmp', 'wb') as out:
        magic, nd, o, c = _copy_head(f, out)
        _encode_cells(filter(None, starmap(cell, _cells_from(f, path, magic, nd, o))), c, out.write)
        out.write(_encode_tail(c))
    os.replace(path + '.tmp', path)


def drop_cells(path, j, indexes):
    """Delete the cells of the cube file at path whose coordinate j (storage order) is one of
    indexes: the bytes of rewrite with a cell function that drops them, but kept records are
    copied as bytes (_drop). Returns the number of deleted cells."""
    new = array('i', range(max(indexes) + 1 if indexes else 0))
    for i in indexes:
        new[i] = -1
    with open(path, 'rb') as f, open(path + '.tmp', 'wb') as out:
        magic, nd, o, c = _copy_head(f, out)
        dropped = _drop(f, path, magic, nd, o, j, new, 0, out.write)
        out.write(_encode_tail(c))
    os.replace(path + '.tmp', path)
    return dropped


def rewrite_numbers(path, plan, chunk=1 << 20):
    """Change the numbers of the cube file at path in their 8 bytes. plan(cube without cells)
    gives number(coords, value), called for every number cell in ascending order, which gives
    the new value. Text cells, coordinates and all other bytes stay: the bytes of rewrite with
    a cell function that keeps coordinates and text, without coding a record anew."""
    with open(path, 'rb') as f:
        c, o = _head_file(f)
        number = plan(c)
        nd, lw = len(c.dims), struct.calcsize('<' + LENGTH[c.magic])
        prefix, length = struct.Struct('<H').unpack_from, struct.Struct('<' + LENGTH[c.magic]).unpack_from
        double = struct.Struct('<d')
        get, put = double.unpack_from, double.pack_into
        fmts = [struct.Struct(f'<{nd - k}I').unpack_from for k in range(nd)]
        sizes = [2 + 4 * (nd - k) for k in range(nd)]
        cur = (0,) * nd
        with open(path + '.tmp', 'wb') as out:
            _copy(f, out, o)
            buf = bytearray()
            while True:
                more = f.read(chunk)
                _tick(f, path)
                if not more:
                    raise ValueError(f'{path}: cells end without 0xFFFF')
                buf += more
                n, p = len(buf), 0
                try:  # a record cut by the end of the piece raises struct.error: read on and parse it again
                    while True:
                        (k,) = prefix(buf, p)
                        if k == 0xFFFF:
                            break
                        if not 1 <= k <= nd:
                            raise ValueError(f'cell prefix {k} at offset {f.tell() - n + p}')
                        q = p + sizes[k - 1]
                        cur = cur[:k - 1] + fmts[k - 1](buf, p + 2)  # again the same, if the record is cut
                        if buf.startswith(TEXT, q):
                            e = q + 8 + lw + length(buf, q + 8)[0]
                            if e > n:
                                raise struct.error
                        else:
                            (v,) = get(buf, q)
                            try:
                                w = number(cur, v)
                            except struct.error as x:  # not a cut record: the except below must not take it
                                raise ValueError(f'{path}: {x}') from x
                            if w is not v:  # the same object keeps its bytes, also a NaN or -0.0
                                put(buf, q, w)
                            e = q + 8
                        p = e
                except struct.error:
                    out.write(buf[:p])
                    del buf[:p]
                    continue
                out.write(buf)  # the last cells, 0xFFFF and what of the end this piece holds
                while piece := f.read(8 << 20):
                    out.write(piece)
                break
    os.replace(path + '.tmp', path)


def rewrite(path, plan):
    """Change the cube file at path without holding its cells in memory.

    plan(cube) gets the cube without cells, may change its head (dims, tables,
    name) and returns None for no change at all, 'same' to keep the cells as they
    are (copied as bytes), or a function cell(coords, value) giving the new
    (coords, value) or None to drop the cell. Cells must stay in ascending order.
    Returns True if the file was written.
    """
    with open(path, 'rb') as f:
        c, o = _head_file(f)
        old_tail = len(_encode_tail(c))  # before plan: it may rename the cube
        nd = len(c.dims)
        cell = plan(c)
        if cell is None:
            return False
        with open(path + '.tmp', 'wb') as out:
            out.write(_encode_head(c))
            if cell == 'same':  # cells and 0xFFFF as bytes, in pieces
                f.seek(o)
                left = os.fstat(f.fileno()).st_size - o - old_tail
                while left > 0:
                    piece = f.read(min(left, 8 << 20))
                    if not piece:
                        raise ValueError(f'{path}: shorter than its cells')
                    out.write(piece)
                    _tick(f, path)
                    left -= len(piece)
            else:
                kept = filter(None, starmap(cell, _cells_from(f, path, c.magic, nd, o)))  # cell gives a (coords, value) pair or None
                _encode_cells(kept, c, out.write)
            out.write(_encode_tail(c))
    os.replace(path + '.tmp', path)
    return True
