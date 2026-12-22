"""Self-check for tm1files.compare: changes a temporary copy with tm1files.model and
checks that compare finds exactly them, cells against a plain by-name comparison.
Runs on the test model of tests/fixture.py.
    prlimit --as=2000000000 python3 tests/compare_check.py
"""
import glob
import json
import math
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tm1files import compare, cub, model, objects  # noqa: E402
import fixture  # noqa: E402


def reorder(path, js):
    """Number the elements of dimensions js backwards in the cube, as after sorting
    a dimension the other way: same data, other indexes and cell order."""
    with open(path, 'rb') as f:
        c = cub.read(f.read())
    top = {j: max(i for _, i in c.tables[j]) + 1 for j in js}
    for j in js:
        c.tables[j] = sorted(((n, top[j] - i) for n, i in c.tables[j]), key=lambda e: e[1])
    c.cells = sorted((tuple(top[j] - x if j in top else x for j, x in enumerate(co)), v) for co, v in c.cells)
    with open(path, 'wb') as f:
        f.write(cub.write(c))


def store_reversed(path):
    """Store the cube's dimensions in reverse order, as TM1 writes a cube whose
    dimensions were reordered: dimension list, tables and coordinates reversed, the
    order field gives each stored dimension its logical position."""
    with open(path, 'rb') as f:
        c = cub.read(f.read())
    c.dims, c.tables, c.order = c.dims[::-1], c.tables[::-1], c.order[::-1]
    c.cells = sorted((co[::-1], v) for co, v in c.cells)
    with open(path, 'wb') as f:
        f.write(cub.write(c))


def sums(path):
    """{measure: total of the numeric cells}, the measure being the logical last dimension."""
    with open(path, 'rb') as f:
        c = cub.read(f.read())
    jm = c.order.index(max(c.order))
    nm = {i: n for n, i in c.tables[jm]}
    out = {}
    for co, v in c.cells:
        if isinstance(v, float):
            out[nm[co[jm]]] = out.get(nm[co[jm]], 0.0) + v
    return {n: v for n, v in out.items() if v}


def check_found(got, pa, pb, flip=False):
    """where and totals of a compare_cub result against a plain comparison by names;
    flip: B stores the dimensions in reverse order."""
    old, new = by_name(pa), by_name(pb)
    if flip:
        new = {k[::-1]: v for k, v in new.items()}
    hit = [{} for _ in got['dimensions_a']]
    for k in [k for k in new if k not in old] + [k for k in old if k not in new or new[k] != old[k]]:
        for j, n in enumerate(k):
            hit[j][n] = hit[j].get(n, 0) + 1
    for w, h in zip(got['where'], hit):
        assert w['elements'] == len(h) and all(h[n] == c for n, c in w['top']), (w, h)
    sa, sb = sums(pa), sums(pb)
    t = {n: (a, b) for n, a, b in got['totals']}
    assert t.keys() == sa.keys() | sb.keys() and all(math.isclose(t[n][0], sa.get(n, 0)) and math.isclose(t[n][1], sb.get(n, 0)) for n in t), (t, sa, sb)


def by_name(path):
    with open(path, 'rb') as f:
        c = cub.read(f.read())
    nm = [{i: n.replace('\t', ':') for n, i in t} for t in c.tables]
    return {tuple(nm[j][x] for j, x in enumerate(co)): v for co, v in c.cells}


if __name__ == '__main__':  # spawned workers (Windows) import this script again
    with tempfile.TemporaryDirectory() as tmp:
        src = fixture.build(os.path.join(tmp, 'src'))
        # chunked reading: records and texts cut at chunk ends give the same cells as cub.read
        for p in sorted(glob.glob(os.path.join(glob.escape(src), '*.cub'))):
            with open(p, 'rb') as f:
                assert list(cub.cells(p, 1000)) == cub.read(f.read()).cells, p
        a, b = os.path.join(tmp, 'a'), os.path.join(tmp, 'b')
        shutil.copytree(src, a, copy_function=shutil.copyfile)
        shutil.copytree(src, b, copy_function=shutil.copyfile)

        same = compare.compare(a, b)
        assert not (same['files']['added'] or same['files']['removed'] or same['files']['changed'] or same['cubes'] or same['texts']), same['files']

        # the same pair again in this process, one file changed at the same size and time: found
        rux = sorted(f for f in os.listdir(b) if f.lower().endswith('.rux'))[0]
        p = os.path.join(b, rux)
        st, raw = os.stat(p), open(p, 'rb').read()
        open(p, 'wb').write(raw[:-1] + (b'#' if raw[-1:] != b'#' else b'!'))
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))
        assert os.stat(p).st_mtime_ns == st.st_mtime_ns and compare.compare(a, b)['files']['changed'] == [rux], 'a result remembered from the last comparison'
        open(p, 'wb').write(raw)

        model.delete_elements(b, 'Customer', ['C_DE_0051'])
        model.randomize_cube(b, 'Sales', 'check', where={'Customer': ['C_DE_0049']})
        with open(os.path.join(b, rux), 'ab') as f:
            f.write(b"\r\n# added by compare_check\r\n")
        open(os.path.join(b, 'new.txt'), 'w').write('x')

        lines = []
        r = compare.compare(a, b, log=lines.append)
        assert lines[0] == 'listing files' and lines[1].startswith('comparing ') and lines[-1] == 'done' and any(l.startswith('cube 1 of ') for l in lines), lines
        assert 'new.txt' in r['files']['added'], r['files']['added']
        dims = {d['name']: d for d in r['dimensions']}
        assert dims['Customer']['removed'] == 1 and dims['Customer']['removed_names'] == ['C_DE_0051'] and dims['Customer']['added'] == 0, dims['Customer']
        assert all(d['status'] == 'changed' and d['added'] == 0 and d['removed'] <= 1 for d in r['dimensions']), r['dimensions']
        assert dims['Customer:KAM']['removed_names'] == ['C_DE_0051'], sorted(dims)  # the hierarchy file too
        # its parents list it as a removed child, with weight, and nothing else
        # one row for it, with the parents it hung under in A
        rows = dims['Customer']['rows']
        assert [(x['kind'], x['element']) for x in rows] == [('deleted', 'C_DE_0051')] and rows[0]['gone'] and not rows[0]['came'], rows
        # in the tree it hangs, struck, under each parent it had in A, below their own parents
        def hits(ts, path=()):
            for t in ts:
                yield from ([(path, t)] if t['name'] == 'C_DE_0051' else []) + list(hits(t['children'], path + (t['name'],)))
        found = list(hits(dims['Customer']['tree']))
        assert {p[-1] for p, _ in found} == {g for g, _ in rows[0]['gone']} and all(t['state'] == 'deleted' and t['link'] == 'gone' and len(p) > 1 for p, t in found), found
        cubes = {c['name']: c for c in r['cubes']}
        assert cubes['Sales']['changed'] > 0, cubes['Sales']
        for name, c in cubes.items():
            assert c['status'] == 'cells' and c['passes'] == 0, c
            old, new = by_name(os.path.join(a, name + '.cub')), by_name(os.path.join(b, name + '.cub'))
            want = (sum(k not in old for k in new), sum(k not in new for k in old), sum(k in new and new[k] != v for k, v in old.items()))
            assert (c['added'], c['removed'], c['changed']) == want, (name, c['added'], c['removed'], c['changed'], want)
            assert all('C_DE_0051' in e['cell'] for e in c['examples'] if e['kind'] == 'removed'), name
            assert (c['cells_a'], c['cells_b']) == (len(old), len(new)), name
            check_found(c, os.path.join(a, name + '.cub'), os.path.join(b, name + '.cub'))
        t = {x['path']: x for x in r['texts']}
        assert t[rux]['plus'] == 2 and t[rux]['minus'] == 0 and t[rux]['kind'] == 'rule', t[rux]
        # texts in the terms of their object: kind, owner, and what changed in a subset, view, chore, process
        assert objects.kind_of('Year}hiers/Fiscal}subs/Last.sub') == {'kind': 'subset', 'name': 'Last', 'owner': None, 'dimension': 'Year:Fiscal'}
        assert objects.kind_of('Admin/Sales}vues/Mine.vue') == {'kind': 'view', 'name': 'Mine', 'owner': 'Admin', 'cube': 'Sales'}
        d = objects.describe('subset', ['278,0', '270,2', '2020', '2021', '275,'], ['278,0', '270,1', '2021', '275,'], 'Year')
        assert d['detail']['lists'] == [{'dimension': 'Year', 'gone': ['2020'], 'came': [], 'gone_n': 1, 'came_n': 0, 'mdx': None, 'title': None}], d
        va = ['7,Year', '270,2', 'All', '2020', '275,', '7,Version', '270,0', '275,9', '{[V].[A]}', '373,2', '2,2020', '1,A']
        vb = ['7,Year', '270,1', 'All', '275,', '7,Version', '270,0', '275,9', '{[V].[B]}', '373,2', '1,All', '1,A']
        d = objects.describe('view', va, vb)
        assert d['summary'] == ['Year: 1 elements out, title 2020 → All', 'Version: MDX'], d['summary']
        d = objects.describe('chore', ['533,1', '6,"p1"', '560,0'], ['533,0', '6,"p1"', '6,"p2"', '560,0'])
        assert d['detail']['fields'] == [['Active', 'yes', 'no'], ['Processes', 'p1', 'p1, p2']], d
        d = objects.describe('process', ['560,0', '572,1', 'x = 1;', '575,0'], ['560,0', '572,1', 'x = 2;', '575,0'])
        assert d['summary'] == ['Prolog'] and '+x = 2;' in d['detail']['sections'][0]['diff'], d
        # elements in another order: matched in slices of the first dimension, results as by name
        p = os.path.join(b, 'Sales.cub')
        before = by_name(p)
        reorder(p, [0, 1])
        assert by_name(p) == before, 'reorder changed data'
        want = cubes['Sales']
        for per_pass in (None, want['cells_a'] // 5):
            got = compare.compare_cub(os.path.join(a, 'Sales.cub'), p, per_pass)
            assert (got['added'], got['removed'], got['changed'], got['cells_a'], got['cells_b']) == \
                (want['added'], want['removed'], want['changed'], want['cells_a'], want['cells_b']), (per_pass, got['passes'], got['added'], got['removed'], got['changed'])
            assert got['passes'] == 1 if per_pass is None else got['passes'] > 2, got['passes']
            check_found(got, os.path.join(a, 'Sales.cub'), p)
        # dimensions stored in another order: same data, and randomize gives the same values
        k = os.path.join(b, 'Terms.cub')
        shutil.copyfile(os.path.join(a, 'Terms.cub'), k)
        store_reversed(k)
        kg = compare.compare_cub(os.path.join(a, 'Terms.cub'), k)
        assert kg['reordered'] and kg['cells_a'] == kg['cells_b'] > 0 and kg['added'] == kg['removed'] == kg['changed'] == 0, kg
        # one cell changed and one gone in the reversed copy: counted on the right dimensions, totals by name
        with open(k, 'rb') as f:
            c = cub.read(f.read())
        nums = [i for i, (_, v) in enumerate(c.cells) if isinstance(v, float)]
        c.cells[nums[0]] = (c.cells[nums[0]][0], c.cells[nums[0]][1] + 1)
        del c.cells[nums[1]]
        # and one customer renamed, the last dimension B stores: its cells only in A and only in B
        x = c.cells[nums[2]][0][2]
        c.tables[2] = [(n + '_NEW' if i == x else n, i) for n, i in c.tables[2]]
        moved = sum(co[2] == x for co, _ in c.cells)
        t1 = os.path.join(tmp, 't1.cub')
        open(t1, 'wb').write(cub.write(c))
        kg = compare.compare_cub(os.path.join(a, 'Terms.cub'), t1)
        assert kg['changed'] == 1 and kg['added'] == moved > 0 and kg['removed'] >= moved + 1, kg
        check_found(kg, os.path.join(a, 'Terms.cub'), t1, flip=True)
        for d in (a, b):
            model.randomize_cube(d, 'Terms', 'order', where={'Customer': ['C_DE_0049']})
        kg = compare.compare_cub(os.path.join(a, 'Terms.cub'), k)
        assert kg['added'] == kg['removed'] == kg['changed'] == 0, (kg['added'], kg['removed'], kg['changed'])
        # inf and NaN: examples stay strict JSON, NaN on both sides is no change; side by side and in passes
        c = cub.read(open(os.path.join(a, 'Sales.cub'), 'rb').read())
        one = c.cells[0][1]
        for name, first in (('n1', float('inf')), ('n2', one)):
            c.cells[0], c.cells[1] = (c.cells[0][0], first), (c.cells[1][0], float('nan'))
            open(os.path.join(tmp, name + '.cub'), 'wb').write(cub.write(c))
        for passes in (0, 1):
            ng = compare.compare_cub(os.path.join(tmp, 'n1.cub'), os.path.join(tmp, 'n2.cub'))
            assert (ng['added'], ng['removed'], ng['changed'], ng['passes']) == (0, 0, 1, passes), (ng['added'], ng['removed'], ng['changed'], ng['passes'])
            assert json.loads(json.dumps(ng, allow_nan=False))['examples'][0]['a'] == 'inf', ng['examples']
            reorder(os.path.join(tmp, 'n2.cub'), [0, 1])
        # a tm1s.cfg next to one folder that counts as binary is left out, not a crash
        for d, raw in ((os.path.join(tmp, 'c1'), b'ServerName=a\r\n'), (os.path.join(tmp, 'c2'), 'ServerName=b\r\n'.encode('utf-16'))):
            os.makedirs(os.path.join(d, 'data'))
            open(os.path.join(d, 'data', 'x.txt'), 'w').write('x')
            open(os.path.join(d, 'tm1s.cfg'), 'wb').write(raw)
        assert not compare.compare(os.path.join(tmp, 'c1', 'data'), os.path.join(tmp, 'c2', 'data'))['texts']
        # cubes in worker processes give the same result; a log that raises (cancel) leaves no worker and no temp file
        compare.CELLS_PER_PASS = 50  # small slices put temp files on disk
        seq = compare.compare(a, b)
        compare.PARALLEL = 0  # the fixture is far below the threshold
        compare.WORKERS = max(2, compare.WORKERS)  # a machine with 2 CPUs would use one process
        tempfile.tempdir = os.path.join(tmp, 'temp')
        os.makedirs(tempfile.tempdir)
        lines = []
        par = compare.compare(a, b, log=lines.append)
        assert any(' processes, largest first' in l for l in lines), lines
        assert json.dumps(par, sort_keys=True) == json.dumps(seq, sort_keys=True), 'pooled result differs'
        # and cubes cut into parts, each part in its own process: the same but for the order the
        # examples of different kinds interleave and the last digits of the totals (other order of adding)
        compare.SPLIT, compare.PART_CELLS = 0, 5
        lines = []
        cut = compare.compare(a, b, log=lines.append)
        assert any(l.endswith(' parts') for l in lines), lines

        def same(x, y):
            tx, ty = x.pop('totals', None), y.pop('totals', None)
            ex, ey = x.pop('examples', []), y.pop('examples', [])
            assert (tx is None) == (ty is None) and all(n == m and math.isclose(p, q) and math.isclose(r, t) for (n, p, r), (m, q, t) in zip(tx or [], ty or [])), (tx, ty)
            assert all([e for e in ex if e['kind'] == k] == [e for e in ey if e['kind'] == k] for k in ('added', 'removed', 'changed')), x['name']
            assert json.dumps(x, sort_keys=True) == json.dumps(y, sort_keys=True), (x['name'], {k: (x[k], y.get(k)) for k in x if x[k] != y.get(k)})
        for x, y in zip(cut['cubes'], seq['cubes']):
            same(dict(x), dict(y))
        assert len(cut['cubes']) == len(seq['cubes']) and cut['dimensions'] == seq['dimensions']
        compare.SPLIT = 1 << 60
        # parts with cells only in B (an element renamed in B's table, so it is missing in A): each
        # counted once, in the part of the key before it, for any size of the parts
        with open(os.path.join(a, 'Sales.cub'), 'rb') as f:
            c = cub.read(f.read())
        x = c.cells[len(c.cells) // 2][0][2]
        c.tables[2] = [(n + '_NEW' if i == x else n, i) for n, i in c.tables[2]]
        sb = os.path.join(tmp, 'sb.cub')
        open(sb, 'wb').write(cub.write(c))
        whole = compare.compare_cub(os.path.join(a, 'Sales.cub'), sb)
        assert whole['added'] > 0 and whole['added'] == whole['removed'] and not whole['passes'], whole
        # and against an empty B: every cell only in A
        e = cub.read(open(sb, 'rb').read())
        e.cells = []
        eb = os.path.join(tmp, 'empty.cub')
        open(eb, 'wb').write(cub.write(e))
        parts = compare._plan(os.path.join(a, 'Sales.cub'), eb, 7)
        m = compare._merge([compare._part(os.path.join(a, 'Sales.cub'), eb, pt) for pt in parts])
        assert m['removed'] == m['cells_a'] == len(c.cells) and m['cells_b'] == 0, m
        for every in (1, 7, 100, 1000):
            parts = compare._plan(os.path.join(a, 'Sales.cub'), sb, every)
            m = compare._merge([compare._part(os.path.join(a, 'Sales.cub'), sb, pt) for pt in parts])
            same(dict(m, name='Sales'), dict(whole, name='Sales'))

        def stop(line):
            if 'cube 1 of' in line:
                raise KeyboardInterrupt('cancelled')
        try:
            compare.compare(a, b, log=stop)
            raise AssertionError('not cancelled')
        except KeyboardInterrupt:
            pass
        import multiprocessing
        assert not multiprocessing.active_children() and not os.listdir(tempfile.tempdir), (multiprocessing.active_children(), os.listdir(tempfile.tempdir))
        print(f"ok: reordered Sales matched in 1 and {got['passes']} passes, cubes in processes as in one, cancel leaves nothing")
        print(f"ok: {len(r['dimensions'])} dimension files, {len(cubes)} cubes, {sum(c['removed'] for c in cubes.values())} cells removed, "
              f"{cubes['Sales']['changed']} changed, {len(r['texts'])} text files, nothing found between equal copies")
