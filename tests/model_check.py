"""Check the tool on a real model: run a few changes on a copy, then check the result
against the source. The source is only read.

    prlimit --as=2000000000 python3 tests/model_check.py <path to a model>/data

The test picks its own subjects from the model:
- a business dimension D used by most cubes, and four of its leaves that hold cells,
  that no rule, process or view names, that no other dimension has and that no
  attribute value names: two are deleted, two renamed;
- a cube R without D that is randomized;
- a cube W without D in which the cells of one element are deleted;
- all users except Admin are deleted.

Then it checks: every .dim and .cub of the result reads and writes back byte for byte;
D and its hierarchies lost or renamed exactly these names; every cube with D holds the
same cells by element name, minus the deleted ones (cell by cell up to CELLS_BY_NAME
cells, by count above); R has the same cells with values scaled within the spread;
W lost exactly the cells of that element; other business cubes are unchanged except for
text attribute values that named a user, which are gone (other text cells naming a user
stay); only Admin is left; chores are inactive.

Exit code 0: all checks passed. 1: a check failed. 2: passed, with findings to read
(names still found by the residue search, steps the model gave nothing to test with).
Memory does not depend on the cube size; the run copies the whole data folder.
"""
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from tm1files import cub, dim, model, run, text  # noqa: E402

CELLS_BY_NAME = 300_000  # cubes with D up to this size are compared cell by cell by name
SPREAD = 0.3
if __name__ == '__main__':  # spawned workers (Windows) import this script again
    src = os.path.abspath(sys.argv[1])
    notes = []


    def plain(n):
        return model._plain(n)


    heads = {}
    for p in model._cube_files(src):
        heads[os.path.basename(p)[:-4]] = cub.read_dims(p)  # dimensions only: element tables are read when needed
    size = {n: os.path.getsize(os.path.join(src, n + '.cub')) for n in heads}
    dims_of = {n: [d for d, _ in ds] for n, ds in heads.items()}
    business = [n for n in heads if not n.startswith('}')]


    def dims_of_head(c):
        return [d for d, _ in c.dims]


    def stream_count(path, j, wanted):
        """(all cells, cells whose coordinate j is in wanted) of a cube file."""
        total = hit = 0
        for co, _ in cub.cells(path):
            total += 1
            hit += co[j] in wanted
        return total, hit


    # --- pick D and four of its leaves
    text_values = set()  # attribute values: renaming or deleting an element changes them too
    for n in heads:
        if n.startswith('}ElementAttributes_'):
            for _, v in cub.cells(os.path.join(src, n + '.cub')):
                if isinstance(v, str):
                    text_values.add(v.lower())
    candidates_d = sorted({d for n in business for d in dims_of[n] if not d.startswith('}') and os.path.isfile(os.path.join(src, d + '.dim'))},
                          key=lambda d: (-sum(d in dims_of[n] for n in business), d))
    D, gone, renamed = None, [], {}
    for d in candidates_d:
        leaves = [n for n, t, _ in model.elements(src, d) if t != 'c']
        if len(leaves) < 6:
            continue
        # the largest cube with D up to 200 MB tells which leaves hold cells
        with_d = sorted((n for n in business if d in dims_of[n] and size[n] <= 200e6), key=size.get, reverse=True)
        probe = next(iter(with_d), None)
        if probe is None:
            continue
        c = cub.read_head(os.path.join(src, probe + '.cub'))
        j = dims_of_head(c).index(d)
        names = {i: plain(n) for n, i in c.tables[j]}
        count = {}
        for co, _ in cub.cells(os.path.join(src, probe + '.cub')):
            count[names[co[j]]] = count.get(names[co[j]], 0) + 1
        shared = model._other_owners(src, d, leaves)
        mentioned = text.references(src, leaves)
        ok = [n for n in leaves if count.get(n) and n not in shared and n not in mentioned and n.lower() not in text_values]
        if len(ok) >= 4:
            ok.sort(key=lambda n: -count[n])
            D, gone = d, ok[:2]
            renamed = {ok[2]: 'TM1DB_CHECK_A', ok[3]: 'TM1DB_CHECK_B'}
            break
    if D is None:
        notes.append('no dimension with four leaves fit for deleting and renaming: delete and rename not tested')

    # --- pick R and W, cubes without D
    rest = sorted((n for n in business if D not in dims_of[n] and size[n] > 0), key=lambda n: -size[n])
    R = next((n for n in rest if size[n] <= 200e6 and any(not isinstance(v, str) for _, v in cub.cells(os.path.join(src, n + '.cub')))), None)
    W, W_dim, W_name = None, None, None
    for n in reversed(rest):  # small ones first
        if n == R or len(dims_of[n]) < 2:
            continue
        c = cub.read_head(os.path.join(src, n + '.cub'))
        x = dims_of[n][0]
        if x.startswith('}') or not os.path.isfile(os.path.join(src, x + '.dim')):
            continue
        leaves = {e for e, t, _ in model.elements(src, x) if t != 'c'}
        names = {i: plain(e) for e, i in c.tables[0]}
        first = next((names[co[0]] for co, _ in cub.cells(os.path.join(src, n + '.cub')) if names[co[0]] in leaves and '\t' not in names[co[0]]), None)
        if first:
            W, W_dim, W_name = n, x, first
            break
    if R is None:
        notes.append('no cube without D with numbers: randomize not tested')
    if W is None:
        notes.append('no cube without D fit for deleting cells: delete_cells not tested')

    users = [n for n, _, _ in model.elements(src, '}Clients')] if os.path.isfile(os.path.join(src, '}Clients.dim')) else []
    users = [n for n in users if n != 'Admin'] if 'Admin' in users else []  # the step keeps Admin; without one it is not tested
    deleted_users = {n.lower() for n in users}

    print(f'model: {len(heads)} cubes; D = {D}: delete {gone}, rename {renamed}; R = {R}; W = {W} without {W_dim} {W_name!r}; {len(users)} users')


    def by_name(path, d, limit):
        """{names of the cell: value} or None for a cube above limit cells."""
        c = cub.read_head(path)
        nm = [{i: n for n, i in t} for t in c.tables]
        out = {}
        for co, v in cub.cells(path):
            out[tuple(nm[j][x] for j, x in enumerate(co))] = v
            if len(out) > limit:
                return None
        return out, dims_of_head(c).index(d)


    def names_user(cube, v):
        """Whether delete_clients empties this cell: a text attribute value that is a deleted user's name.
    Other text cells naming a user (a comment author) stay."""
        return os.path.basename(cube).startswith('}ElementAttributes_') and isinstance(v, str) and v.lower() in deleted_users


    def left_cells(path):
        """Cells of a source cube without those delete_clients empties."""
        return ((co, v) for co, v in cub.cells(path) if not names_user(path, v))


    # the cubes with D; the source stays as it is, so each is compared with it after the run, one at a time
    with_d = sorted(n for n in heads if D and D in dims_of[n])

    steps = []
    if D:
        steps += [{'step': 'delete_elements', 'dimension': D, 'names': gone}, {'step': 'rename_elements', 'dimension': D, 'mapping': renamed}]
    if R:
        steps.append({'step': 'randomize_cube', 'cube': R, 'seed': 'check', 'spread': SPREAD})
    if W:
        steps.append({'step': 'delete_cells', 'cube': W, 'where': {W_dim: [W_name]}})
    if users:
        steps.append({'step': 'delete_clients', 'force': True})

    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, 'data')
        log = []
        run.run({'source': src, 'target': out, 'steps': steps}, log=log.append)
        print('\n'.join(l for l in log if l.startswith(('copied', 'step', 'residues', 'warning', 'done'))))

        # every written .dim and .cub reads and writes back byte for byte
        r = subprocess.run([sys.executable, os.path.join(ROOT, 'tests', 'roundtrip.py'), out], capture_output=True, text=True)
        assert r.returncode == 0, 'result does not read back:\n' + r.stdout
        print('ok: result reads back byte for byte: ' + ', '.join(r.stdout.split('\n')[:2]))

        if D:
            for p in model._dim_files(out, D):
                names = {e.name for e in dim.read(open(p, 'rb').read()).elements}
                assert not names & (set(gone) | set(renamed)), (p, names & (set(gone) | set(renamed)))
            main = {n for n, _, _ in model.elements(out, D)}
            assert set(renamed.values()) <= main, sorted(set(renamed.values()) - main)
            lost = 0
            by_cells = 0
            for n in with_d:
                p = os.path.join(out, n + '.cub')
                got = by_name(os.path.join(src, n + '.cub'), D, CELLS_BY_NAME)
                if got is not None:
                    cells, j = got
                    want = {}
                    for k, v in cells.items():
                        e = plain(k[j])
                        if e in gone:
                            lost += 1
                            continue
                        if e in renamed:
                            k = k[:j] + (k[j][:len(k[j]) - len(e)] + renamed[e],) + k[j + 1:]
                        if not names_user(n, v):
                            want[k] = v
                    del cells, got
                    have, _ = by_name(p, D, float('inf'))
                    assert have == want, f'{n}: cells by name differ, {len(set(have) ^ set(want))} keys, ' \
                                         f'{sum(have[k] != want[k] for k in set(have) & set(want))} values'
                    del have, want
                    by_cells += 1
                else:
                    c = cub.read_head(os.path.join(src, n + '.cub'))
                    j = dims_of_head(c).index(D)
                    dead = {i for e, i in c.tables[j] if plain(e) in gone}
                    total, hit = stream_count(os.path.join(src, n + '.cub'), j, dead)
                    lost += hit
                    named = sum(1 for co, v in cub.cells(os.path.join(src, n + '.cub')) if co[j] not in dead and names_user(n, v))
                    have = sum(1 for _ in cub.cells(p))
                    assert have == total - hit - named, f'{n}: {have} cells, expected {total} - {hit} of deleted elements - {named} naming a deleted user'
            assert lost > 0, 'the deleted leaves held no cells'
            print(f'ok: {D}: {len(gone)} deleted, {len(renamed)} renamed in {len(model._dim_files(out, D))} dimension files and {len(with_d)} cubes, '
                  f'{lost} cells gone, {by_cells} cubes compared cell by cell')

        def pairs(n):
            return zip(left_cells(os.path.join(src, n + '.cub')), cub.cells(os.path.join(out, n + '.cub')))

        if R:
            changed = numbers = 0
            for (c0, a), (c1, b) in pairs(R):
                assert c0 == c1, f'{R}: cells moved'
                if isinstance(a, str):
                    assert b == a, f'{R}: text changed'
                    continue
                numbers += 1
                changed += a != b
                assert b != 0 and (a > 0) == (b > 0), f'{R}: sign or zero {a} -> {b}'
                assert (1 - SPREAD) * abs(a) - 0.5 <= abs(b) <= (1 + SPREAD) * abs(a) + 0.5, f'{R}: {a} -> {b} outside the spread'
                assert a != int(a) or b == int(b), f'{R}: whole number {a} -> {b}'
            assert sum(1 for _ in cub.cells(os.path.join(out, R + '.cub'))) == sum(1 for _ in left_cells(os.path.join(src, R + '.cub'))), f'{R}: cell count'
            print(f'ok: {R}: {changed} of {numbers} numbers changed, all within ±{SPREAD:.0%}, cells in place')

        if W:
            c = cub.read_head(os.path.join(src, W + '.cub'))
            dead = set(model._cell_filter(src, c, {W_dim: [W_name]})[0])
            left = ((co, v) for co, v in left_cells(os.path.join(src, W + '.cub')) if co[0] not in dead)
            removed = sum(1 for co, _ in cub.cells(os.path.join(src, W + '.cub')) if co[0] in dead)
            assert list(left) == list(cub.cells(os.path.join(out, W + '.cub'))), f'{W}: other cells changed'
            assert removed > 0
            print(f'ok: {W}: {removed} cells of {W_dim} {W_name!r} deleted, all others unchanged')

        same = 0
        for n in business:
            if n in with_d or n in (R, W):
                continue
            a, b = (open(os.path.join(f, n + '.cub'), 'rb').read() for f in (src, out))
            if a != b:
                for (c0, x), (c1, y) in pairs(n):
                    assert c0 == c1 and y == x, f'{n}: changed, but no step touches it'
            same += 1
        print(f'ok: {same} other business cubes unchanged (text cells naming a user excepted)')

        if users:
            now = [n for n, _, _ in model.elements(out, '}Clients')]
            assert now == ['Admin'], f'users left: {now[:5]}'
            folders = [f for f in os.listdir(out) if f.lower() in deleted_users and os.path.isdir(os.path.join(out, f))]
            assert not folders, f'private folders left: {folders[:5]}'
            print(f'ok: {len(users)} users deleted, with their private folders')

        chores = [n for n in os.listdir(out) if n.lower().endswith('.cho')]
        assert not any(l.lstrip(b'\xef\xbb\xbf') == b'533,1' for n in chores for l in open(os.path.join(out, n), 'rb').read().splitlines())
        print(f'ok: {len(chores)} chores inactive')

        m = next((l for l in log if l.startswith('residues: ')), None)
        if m and not m.startswith('residues: 0 '):
            notes.append(m)

    for n in notes:
        print('note: ' + n)
    print('passed' + (' with notes' if notes else ''))
    sys.exit(2 if notes else 0)
