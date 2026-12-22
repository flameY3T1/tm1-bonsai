"""Round trip proof: read every .dim and .cub below a data directory, write it
back from the parsed structure, and compare the bytes with the original.

Run from the repository root:
    prlimit --as=2000000000 python3 tests/roundtrip.py <path to a model>/data [--max-mb N]

Cubes above SMALL (16 MB) are checked as a stream: the head is read from the file, the cells
are read in chunks, encoded again and compared piece by piece with the file, so memory
does not depend on the cube size. --max-mb skips larger files (reported as skipped).
Files above PROGRESS get a line of their own while they are checked.
"""
import collections
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tm1files import cub, dim, model  # noqa: E402

SMALL = 16 << 20     # cubes up to this size are also read whole and compared with the chunked reading
PROGRESS = 50 << 20


def cube_streamed(p):
    """None if the cube writes back byte for byte, else what differs. Memory stays small."""
    with open(p, 'rb') as f:
        c, _ = cub._head_file(f)
        if cub._head_file(f, 16)[0] != c:
            return 'head read in pieces differs'
        head = bytes(cub._encode_head(c))
        f.seek(0)
        if f.read(len(head)) != head:
            return 'head differs'
        pos, bad = [len(head)], []

        def sink(b):
            f.seek(pos[0])
            if not bad and f.read(len(b)) != b:
                bad.append(pos[0])
            pos[0] += len(b)
        cub._encode_cells(cub.cells(p), c, sink)
        if bad:
            return f'cells differ from offset {bad[0]}'
        f.seek(pos[0])
        if f.read() != cub._encode_tail(c):
            return 'end differs'
    return None


def check(p, kind):
    if kind == 'cub' and os.path.getsize(p) > SMALL:
        return cube_streamed(p)
    with open(p, 'rb') as fh:
        b = fh.read()
    mod = dim if kind == 'dim' else cub
    if mod.write(mod.read(b)) != b:
        return 'bytes differ'
    if kind == 'cub':
        # the head read from the file in growing pieces, from 16 bytes up, and the cells in chunks
        with open(p, 'rb') as fh:
            head = cub._head_file(fh, 16)
        if head != cub._head(b) or list(cub.cells(p, 1000)) != cub.read(b).cells:
            return 'chunked reading differs'
    return None


def main():
    args = sys.argv[1:]
    max_mb = None
    if '--max-mb' in args:
        i = args.index('--max-mb')
        max_mb = float(args[i + 1])
        del args[i:i + 2]
    root = args[0]
    stat = collections.Counter()
    bad, skipped = [], []
    start = time.monotonic()
    for folder, _, files in os.walk(root):
        for f in sorted(files):
            # backups are named like `KAM.dim.20261003062946`; `}bedrock.dim.clone.pro` is a process
            kind = next((k for k in ('dim', 'cub') if model.BACKUP.sub('', f).lower().endswith('.' + k)), None)
            if kind is None:
                continue
            p = os.path.join(folder, f)
            size = os.path.getsize(p)
            if max_mb is not None and size > max_mb * 1e6:
                skipped.append((os.path.relpath(p, root), size))
                continue
            t = time.monotonic()
            if size > PROGRESS:
                print(f'  {os.path.relpath(p, root)}, {size / 1e6:,.0f} MB ...', end='', flush=True)
            try:
                err = check(p, kind)
            except Exception as e:  # report every file, do not stop at the first
                err = repr(e)
            if size > PROGRESS:
                print(f' {"ok" if err is None else "FAILED"} in {time.monotonic() - t:.0f} s, {time.monotonic() - start:.0f} s so far', flush=True)
            stat[kind, err is None] += 1
            if err:
                bad.append((os.path.relpath(p, root), size, err))
    for (kind, ok), n in sorted(stat.items()):
        print(f'{kind}: {n} {"identical" if ok else "FAILED"}')
    if skipped:
        print(f'skipped above {max_mb:g} MB: {len(skipped)} files, ' + ', '.join(f'{p} ({s / 1e6:,.0f} MB)' for p, s in skipped[:10]))
    kinds = collections.Counter(re.sub(r'[0-9]+', 'N', err)[:70] for _, _, err in bad)
    for k, n in kinds.most_common():
        print(f'  {n} x {k}')
    for p, size, err in bad[:40]:
        print(f'  {p} ({size} bytes): {err[:150]}')
    sys.exit(1 if bad else 0)


if __name__ == '__main__':
    main()
