"""Self-check for tm1files.model on the test model of tests/fixture.py.

Compares cube contents by element name before and after renames and deletions.
    prlimit --as=2000000000 python3 tests/edit.py
"""
import glob
import os
import shutil
import sys
import tempfile
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tm1files import compare, cub, dim, model, run, text  # noqa: E402
import fixture  # noqa: E402

DIM = 'Customer'
RENAME = {'C_DE_0050': 'CUST_X', 'C_DE_0060': 'CUST_Y', 'KAM_03': 'KAM_Z'}  # two leaves, one consolidation of hierarchy KAM
DELETE = {'C_DE_0051', 'C_DE_0059', 'C_AT_0001'}


def by_name(data):
    """{cube: (position of DIM, {tuple of element names: value})} for every cube that uses DIM."""
    out = {}
    for p in glob.glob(os.path.join(glob.escape(data), '*.cub')):
        with open(p, 'rb') as f:
            c = cub.read(f.read())
        dims = [d for d, _ in c.dims]
        if DIM in dims and c.tables:
            nm = [{i: n for n, i in t} for t in c.tables]
            out[os.path.basename(p)] = dims.index(DIM), {tuple(nm[j][x] for j, x in enumerate(co)): v for co, v in c.cells}
    return out


def expect_error(kind, call):
    try:
        call()
    except kind:
        return
    raise AssertionError(f'{kind.__name__} expected')


if __name__ == '__main__':  # spawned workers (Windows) import this script again
    with tempfile.TemporaryDirectory() as tmp:
        src = fixture.build(os.path.join(tmp, 'src'))
        data = os.path.join(tmp, 'data')
        # as a run copies: without logs and timestamped backups
        shutil.copytree(src, data, copy_function=shutil.copyfile, ignore=lambda _, names: [n for n in names if compare.derived(n) and not n.endswith('.feeders')])
        assert not model.remove_feeders(data, 'Terms') and model.remove_feeders(data, 'Sales') == [os.path.join(data, 'Sales.feeders')]
        assert not any(model.BACKUP.search(f) for _, _, fs in os.walk(data) for f in fs)
        private = os.path.join(data, fixture.USERS[0])
        os.makedirs(os.path.join(data, 'gone.user', 'Finance}vues'))  # folder of a user the server no longer knows
        os.makedirs(os.path.join(data, 'gone.user', '}sandboxes'))
        os.makedirs(os.path.join(data, 'Namespace', 'some.user', 'Finance}vues'))  # not a plain user folder: stays
        os.makedirs(os.path.join(data, 'Namespace', 'backup', 'logs'))  # other content: stays
        os.makedirs(os.path.join(data, 'Namespace', 'empty'))  # in a namespace an empty folder was a user's: goes
        os.makedirs(os.path.join(data, 'import', 'archive'))  # no namespace: its empty folder stays
        os.makedirs(os.path.join(data, 'Namespace', 'Admin', 'Finance}vues'))
        os.makedirs(os.path.join(data, 'Admin', '}sandboxes'))
        os.makedirs(os.path.join(data, fixture.USERS[1], 'notes'))  # a deleted user's folder goes as a whole
        # only kept users keep private views, subsets and sandboxes; a user without any change counts as kept
        gone = model._private_folders(data, {'admin'} | {u.lower() for u in fixture.USERS[2:]}, {fixture.USERS[1].lower()})
        assert sorted(os.path.relpath(p, data) for p in gone) == sorted([fixture.USERS[0], fixture.USERS[1], 'gone.user', os.path.join('Namespace', 'some.user'), os.path.join('Namespace', 'empty')]), gone
        assert sorted(os.listdir(os.path.join(data, 'Namespace'))) == ['Admin', 'backup'] and os.path.isdir(os.path.join(data, 'import', 'archive')) and not os.path.exists(os.path.join(data, fixture.USERS[1]))
        assert os.path.isdir(os.path.join(data, 'Admin', '}sandboxes')) and os.path.isdir(os.path.join(data, 'Finance}vues')) and not os.path.exists(private)
        for f in ('Namespace', 'Admin', 'import'):
            shutil.rmtree(os.path.join(data, f))
        # sandboxes=False: kept users lose their sandboxes, nothing else
        boxes = fixture.build(os.path.join(tmp, 'boxes'))
        for d in ('Admin/}sandboxes/1', 'Admin/Finance}vues', 'Namespace/Admin/}sandboxes/2', 'Namespace/Admin/Finance}vues'):
            os.makedirs(os.path.join(boxes, *d.split('/')))
        out = model.delete_clients(boxes, keep=['Admin'], force=True, sandboxes=False)
        assert {os.path.join(boxes, 'Admin', '}sandboxes'), os.path.join(boxes, 'Namespace', 'Admin', '}sandboxes')} <= set(out), out
        assert os.listdir(os.path.join(boxes, 'Admin')) == ['Finance}vues'] and os.listdir(os.path.join(boxes, 'Namespace', 'Admin')) == ['Finance}vues']
        before = by_name(data)

        renamed = model.rename_elements(data, DIM, RENAME)
        after = by_name(data)
        swap = lambda n: n[:len(n) - len(model._plain(n))] + RENAME.get(model._plain(n), model._plain(n))  # noqa: E731
        for name, (j, cells) in before.items():
            assert after[name][1] == {k[:j] + (swap(k[j]),) + k[j + 1:]: v for k, v in cells.items()}, f'rename changed data in {name}'
        assert any('\tKAM_Z' in k[j] for j, cells in after.values() for k in cells), 'hierarchy entry not renamed'

        deleted = model.delete_elements(data, DIM, DELETE)
        final = by_name(data)
        lost = 0
        for name, (j, cells) in after.items():
            want = {k: v for k, v in cells.items() if k[j] not in DELETE}
            lost += len(cells) - len(want)
            assert final[name][1] == want, f'delete changed other data in {name}'
        assert lost > 0
        for p in model._dim_files(data, DIM):
            d = dim.read(open(p, 'rb').read())
            names = [e.name for e in d.elements]
            assert not (set(RENAME) | DELETE) & set(names)
            assert all(0 <= k < len(names) for e in d.elements for k, _ in e.children)
        for p in glob.glob(os.path.join(glob.escape(data), '**', '*'), recursive=True):
            if os.path.isfile(p):
                b = open(p, 'rb').read()
                left = [n for n in (set(RENAME) | DELETE) if n.encode() in b]
                assert not left, f'{left} left in {p}'

        # subsets and views: static lists, MDX and titles follow, lists of other dimensions stay
        lines = lambda *p: open(os.path.join(data, *p), 'rb').read().decode('utf-8-sig').split('\r\n')  # noqa: E731
        assert lines('Customer}subs', 'Key.sub')[8:] == ['270,3', 'CUST_X', 'C_DE_0052', 'CUST_Y', ''], lines('Customer}subs', 'Key.sub')
        assert lines('Customer}hiers', 'KAM}subs', 'Mine.sub')[8:] == ['270,2', 'KAM_Z', 'CUST_X', '']
        mdx = '{[Customer].[CUST_X],[Customer].[C_DE_0052]}'
        assert lines('Customer}subs', 'Top.sub')[5:7] == [f'275,{len(mdx)}', mdx]
        view = lines('Terms}vues', 'ByCustomer.vue')
        assert view[3:7] == ['7,Customer', '270,2', 'C_DE_0052', 'CUST_Y'] and view[13:16] == ['7,Customer', '270,1', 'CUST_Y'], view
        assert view[view.index('373,3'):][:4] == ['373,3', '1,C_DE_0052', '1,CUST_X', '1,CUST_Y'] and view[-4:] == ['377,2', '270', '7', ''], view
        assert not text.follow_lists(data, 'Product', {'CUST_X': 'x', 'C_DE_0052': None}) and text.follow_lists(data, 'Product', {'Key': 'K'})

        # a consolidation: only the node goes, its children stay with their other parent
        model.delete_elements(data, DIM, ['CR_DE_DIRECT'])
        els = dim.read(open(os.path.join(data, DIM + '.dim'), 'rb').read()).elements
        parents = [e.name for e in els if any(els[k].name == fixture.CHANNEL_CHILD for k, _ in e.children)]
        assert 'CR_DE_DIRECT' not in [e.name for e in els] and parents == ['CH_ONLINE'], parents
        c = cub.read(open(os.path.join(data, '}ElementAttributes_' + DIM + '.cub'), 'rb').read())
        assert not any(n == 'CR_DE_DIRECT' for t in c.tables for n, _ in t)
        assert not any(v == 'CR_DE_DIRECT' for _, v in c.cells), 'attribute Region still names the deleted consolidation'

        # names that rules mention: rename follows into the text, delete refuses, ambiguous names are refused
        refs = text.references(data, [e.name for e in dim.read(open(os.path.join(data, 'Account.dim'), 'rb').read()).elements])
        assert refs, 'the test model names accounts in rules and processes'
        used = sorted(refs)[0]
        expect_error(ValueError, lambda: model.delete_elements(data, 'Account', [used]))
        files = model.rename_elements(data, 'Account', {used: 'ACCOUNT_NEW'})
        raw = b''.join(open(p, 'rb').read() for p in text.files(data))
        assert ("'" + used + "'").encode() not in raw and ('[' + used + ']').encode() not in raw, 'old name left in text'
        assert not text.references(data, [used]) and len(text.references(data, ['ACCOUNT_NEW'])['ACCOUNT_NEW']) == len(refs[used])
        assert any(f.lower().endswith(text.EXTENSIONS) for f in files)
        expect_error(ValueError, lambda: model.rename_elements(data, 'Currency', {'EUR': 'EURO'}))
        expect_error(KeyError, lambda: model.rename_elements(data, DIM, {'no_such_element': 'x'}))
        expect_error(ValueError, lambda: model.rename_elements(data, DIM, {'CUST_X': 'CUST_Y'}))
        expect_error(ValueError, lambda: model.rename_elements(data, DIM, {'CUST_X': 'cust _Y'}))  # TM1 ignores case and spaces
        expect_error(ValueError, lambda: model.rename_elements(data, DIM, {'CUST_X': 'NEW_A', 'CUST_Y': 'new_a'}))
        for p in text.files(data):
            for m in text.MDX_LENGTH.finditer(text._read(p)):
                assert int(m.group(1)) == len(m.group(2).encode('utf-8', 'surrogateescape')), f'MDX length wrong in {p}'
        n_cubes = len(before)
        del before, after, final  # three copies of all cells; free them before the next block

        # randomize: same cells, same texts, bounded change, repeatable, depends on the seed
        def numbers(name):
            c = cub.read(open(os.path.join(data, name + '.cub'), 'rb').read())
            return [co for co, _ in c.cells], [v for _, v in c.cells]

        for name in ('Sales', 'SalesComment'):
            shutil.copyfile(os.path.join(src, name + '.cub'), os.path.join(data, name + '.cub'))
        co0, v0 = numbers('Sales')
        t0 = numbers('SalesComment')
        changed = model.randomize_cube(data, 'Sales', seed='a', spread=0.3)
        co1, v1 = numbers('Sales')
        assert co1 == co0 and changed > 0.5 * len(v0)  # small whole numbers such as 1 round back to themselves
        assert all(b != 0 and (a > 0) == (b > 0) and (0.7 * abs(a) - 0.5 <= abs(b) <= 1.3 * abs(a) + 0.5) for a, b in zip(v0, v1))
        assert all(b == int(b) for a, b in zip(v0, v1) if a == int(a))
        model.randomize_cube(data, 'SalesComment', seed='a')
        t1 = numbers('SalesComment')
        assert t1[0] == t0[0] and [x for x in t1[1] if isinstance(x, str)] == [x for x in t0[1] if isinstance(x, str)]
        shutil.copyfile(os.path.join(src, 'Sales.cub'), os.path.join(data, 'Sales.cub'))
        model.randomize_cube(data, 'Sales', seed='a', spread=0.3)
        assert numbers('Sales')[1] == v1, 'same seed must give same values'
        shutil.copyfile(os.path.join(src, 'Sales.cub'), os.path.join(data, 'Sales.cub'))
        only = model.randomize_cube(data, 'Sales', seed='b', where={'Version': ['PLAN']})
        v2 = numbers('Sales')[1]
        assert v2 != v1 and 0 < only < changed and sum(a != b for a, b in zip(v0, v2)) == only
        c = cub.read(open(os.path.join(src, 'Sales.cub'), 'rb').read())
        c.cells[0] = (c.cells[0][0], float('inf'))
        with open(os.path.join(data, 'Sales.cub'), 'wb') as f:
            f.write(cub.write(c))
        model.randomize_cube(data, 'Sales', seed='a')
        assert numbers('Sales')[1][0] == float('inf'), 'a stored inf stays and does not stop the step'
        shutil.copyfile(os.path.join(src, 'Sales.cub'), os.path.join(data, 'Sales.cub'))
        print(f'ok: randomize changed {changed} of {len(v0)} cells, {only} with filter')

        # a filter on a consolidation covers every hierarchy, also below a node that both hierarchies name
        h = os.path.join(tmp, 'hier')
        os.makedirs(os.path.join(h, 'D}hiers'))
        fixture._put_dim(h, fixture.Dimension('D').add('All', 'c', ['Group']).add('Group', 'c', ['A']).add('A').add('X'))
        fixture._put_dim(h, fixture.Dimension('Alt').add('All', 'c', ['Group']).add('Group', 'c', ['B']).add('B'), 'D}hiers')
        fixture._put_dim(h, fixture.Dimension('M').add('v'))
        fixture._put_cube(h, 'H', [('D', ['A', 'X', 'Alt\tB']), ('M', ['v'])], {('A', 'v'): 100.0, ('X', 'v'): 300.0, ('Alt\tB', 'v'): 200.0})
        assert model.randomize_cube(h, 'H', seed='a', where={'D': ['All']}) == 2
        got = [v for _, v in cub.read(open(os.path.join(h, 'H.cub'), 'rb').read()).cells]
        assert got[0] != 100 and got[1] == 300 and got[2] != 200, got
        assert model.delete_cells(h, 'H', where={'D': ['All']}) == 2
        assert [v for _, v in cub.read(open(os.path.join(h, 'H.cub'), 'rb').read()).cells] == [300.0]
        print('ok: a filter reaches the leaves of both hierarchies below a shared node')

        # a short name can be found where an index meets the next length: 'A' after index 1 before a name of 65 bytes
        long_b = 'B' * 65
        for change, want in (({'rename': {'A': 'New'}}, {'New': 1.0, long_b: 2.0, 'C': 3.0}), ({'gone': ['A']}, {long_b: 2.0, 'C': 3.0})):
            fixture._put_cube(h, 'S', [('D', ['A', long_b, 'C']), ('M', ['v'])], {('A', 'v'): 1.0, (long_b, 'v'): 2.0, ('C', 'v'): 3.0})
            assert cub.edit_table(os.path.join(h, 'S.cub'), 'D', **change)
            c = cub.read(open(os.path.join(h, 'S.cub'), 'rb').read())
            nm = {i: n for n, i in c.tables[0]}
            assert {nm[co[0]]: v for co, v in c.cells} == want, (change, c.tables[0])
        # deleting entries copies cell records as bytes (cub._drop): same bytes as decoding, deleting and
        # encoding, in pieces of 7 bytes so that records are cut, with text cells, at every dimension
        names = [[f'{d}{i}' for i in range(n)] for d, n in (('a', 6), ('b', 5), ('c', 4))]
        cells = {(x, y, z): ('T' * (i + 1) if k == 0 else float(i * 10 + j + k + 1))
                 for i, x in enumerate(names[0]) for j, y in enumerate(names[1]) for k, z in enumerate(names[2]) if (i * 7 + j * 3 + k) % 3}
        chunk = cub._drop.__defaults__
        cub._drop.__defaults__ = (7,)
        try:
            for j in range(3):
                for gone in (names[j][::2], names[j][:1], names[j][-1:]):
                    fixture._put_cube(h, 'P', [(d, n) for d, n in zip('ABC', names)], cells)
                    c = cub.read(open(os.path.join(h, 'P.cub'), 'rb').read())
                    dead = {i for n, i in c.tables[j] if n in gone}
                    new = {i: i - sum(d < i for d in dead) for _, i in c.tables[j]}
                    c.dims[j] = (c.dims[j][0], c.dims[j][1] - len(dead))
                    c.tables[j] = [(n, new[i]) for n, i in c.tables[j] if i not in dead]
                    c.cells = [(co[:j] + (new[co[j]],) + co[j + 1:], v) for co, v in c.cells if co[j] not in dead]
                    assert cub.edit_table(os.path.join(h, 'P.cub'), 'ABC'[j], gone=gone)
                    assert open(os.path.join(h, 'P.cub'), 'rb').read() == cub.write(c), (j, gone)
            # deleting cells (cub.drop_cells) and changing numbers in place (cub.rewrite_numbers): same bytes as
            # cub.rewrite, in both formats, with NaN, infinity and -0.0, nothing, some or all deleted, pieces of 1, 7, 8 bytes
            p, q = os.path.join(h, 'P.cub'), os.path.join(h, 'Q.cub')
            odd = dict(cells)
            odd.update({(names[0][i], names[1][0], names[2][3]): x for i, x in enumerate((float('nan'), float('inf'), float('-inf'), -0.0))})
            fixture._put_cube(h, 'P', [(d, n) for d, n in zip('ABC', names)], odd)
            whole = cub.read(open(p, 'rb').read())
            for magic in (cub.MAGIC, cub.OLD):
                whole.magic = magic
                for j in range(3):
                    for size in (1, 7, 8):
                        cub._drop.__defaults__ = (size,)
                        for dead in (set(), {2, 3, 5}, {i for _, i in whole.tables[j]}):
                            for x in (p, q):
                                with open(x, 'wb') as f:
                                    f.write(cub.write(whole))
                            assert cub.drop_cells(p, j, dead) == sum(co[j] in dead for co, _ in whole.cells)
                            cub.rewrite(q, lambda c: lambda co, v: None if co[j] in dead else (co, v))
                            assert open(p, 'rb').read() == open(q, 'rb').read(), (magic, j, size, dead)
                        for x in (p, q):
                            with open(x, 'wb') as f:
                                f.write(cub.write(whole))
                        cub.rewrite_numbers(p, lambda c: lambda co, v: v * 3 if co[j] % 2 else v, chunk=size)
                        cub.rewrite(q, lambda c: lambda co, v: (co, v * 3 if co[j] % 2 and not isinstance(v, str) else v))
                        assert open(p, 'rb').read() == open(q, 'rb').read(), (magic, j, size)
        finally:
            cub._drop.__defaults__ = chunk
        # a cube overwritten in place with its old mtime is read again, not from the offsets of the old one
        p = os.path.join(h, 'Z.cub')
        fixture._put_cube(h, 'Z', [('D', ['A'])], {('A',): 'Old'})
        st = os.stat(p)
        assert list(cub.cells(p)) == [((1,), 'Old')]
        fixture._put_cube(h, 'Z', [('D', ['AB'])], {('AB',): 'XX'})
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))
        assert list(cub.cells(p)) == [((1,), 'XX')]
        # a .dim cut inside a list of children is a format error, not an endless loop
        q = fixture._put_dim(h, fixture.Dimension('T').add('All', 'c', ['a', 'b']).add('a').add('b'))
        whole = open(q, 'rb').read()
        assert [k for _, _, k in dim.entries(q)] == [2, 0, 0] and list(dim.kept_mask(q, ['a'])) == [1, 1, 0]
        with open(q, 'wb') as f:
            f.write(whole[:whole.find(b'\xff\xff\xff\xff')])
        for call in (lambda: list(dim.entries(q)), lambda: dim.kept_mask(q, ['a']), lambda: dim.rewrite(q, gone=['b'])):
            expect_error(ValueError, call)
        # above MANY names a word name written with spaces is still found
        r = os.path.join(tmp, 'res')
        os.makedirs(r)
        with open(os.path.join(r, 'x.txt'), 'w') as f:
            f.write('KAM 05')
        for extra in (0, model.MANY):
            assert model.residues(r, ['KAM05'] + [f'E{i}' for i in range(extra)]) == {'KAM05': ['x.txt']}
        # workbooks: only the names given as zipped are searched there
        with zipfile.ZipFile(os.path.join(r, 'w.xlsx'), 'w') as z:
            z.writestr('a.xml', '<t>KAM05 OLD1</t>')
        assert model.residues(r, ['KAM05', 'OLD1'], zipped=['OLD1']) == {'KAM05': ['x.txt'], 'OLD1': ['w.xlsx']}
        assert model.residues(r, ['KAM05'], zipped=[]) == {'KAM05': ['x.txt']}
        # in parallel processes the same places as in one
        whole = model.residues(src, ['EUR', 'Admin', fixture.USERS[1]])
        assert whole, whole
        counted = model.summary(src)
        model.PARALLEL, keep = 0, model.PARALLEL
        try:
            assert model.residues(src, ['EUR', 'Admin', fixture.USERS[1]]) == whole
            lines = []
            assert model.summary(src, log=lines.append) == counted and len(lines) == len(counted['cubes']) + 1, lines
        finally:
            model.PARALLEL = keep
        # a long residue list: the files with the most names first, then the first names only; short names marked
        few = run._residue_lines({'x': ['a.pro'], 'KAM05': ['b.cub']})
        assert few == '\n  KAM05: b.cub\n  x (short name, hits may be other text): a.pro', few
        many = run._residue_lines({f'N{i:04d}': ['big.dim'] + (['small.pro'] if i < 3 else []) for i in range(run.RESIDUES_LISTED + 5)})
        assert many.startswith('\n  most names in: big.dim 105, small.pro 3\n  N0000: big.dim, small.pro') and many.endswith('\n  and 5 more names'), many
        print('ok: short names in element tables, cache after overwrite, cut .dim, spaced residues, workbooks, parallel')

        # delete whole cubes: mentioned ones only with force, own dimensions and control cube entries go too
        expect_error(KeyError, lambda: model.delete_cube(data, 'no_such_cube'))
        expect_error(ValueError, lambda: model.delete_cube(data, 'SalesComment'))  # in a list inside one process string
        # a cube named like a dimension that other cubes use: the dimension and its control entries stay
        shutil.copyfile(os.path.join(data, 'zz_scratch.cub'), os.path.join(data, 'Version.cub'))
        model.delete_cube(data, 'Version', force=True)
        assert not os.path.exists(os.path.join(data, 'Version.cub')) and os.path.exists(os.path.join(data, 'Version.dim'))
        c = cub.read(open(os.path.join(data, '}DimensionProperties.cub'), 'rb').read())
        assert 'Version' in {n for t in c.tables for n, _ in t}, 'dimension entry lost with the cube of the same name'
        gone_files = model.delete_cube(data, 'zz_scratch') + model.delete_cube(data, 'Season', force=True)
        assert not any(os.path.exists(os.path.join(data, f)) for f in ('zz_scratch.cub', 'zz_d1.dim', 'zz_d2.dim', 'Season.cub', 'SeasonMeasure.dim',
                                                                        '}ElementAttributes_SeasonMeasure.cub'))
        assert all(os.path.exists(os.path.join(data, f)) for f in ('Version.dim', 'Period.dim', 'Sales.cub'))
        for f in ('}CubeProperties', '}CubeSecurity', '}DimensionProperties', '}StatsByCube'):
            c = cub.read(open(os.path.join(data, f + '.cub'), 'rb').read())
            left = {n for t in c.tables for n, _ in t} & {'zz_scratch', 'Season', 'SeasonMeasure', 'zz_d1', 'zz_d2'}
            assert not left, f'{left} left in {f}'
        print(f'ok: two cubes deleted, {len(gone_files)} files removed or changed')

        # keep only one product line: it, what is below it and the totals above stay
        stay = model.kept(data, 'Product', ['L_CITY'])
        products = {n for n, _, _ in model.elements(data, 'Product')}
        # a cube whose Product table holds only products that go, Product not last: it ends up without cells
        other = next(n for n in sorted(products - stay) if n.startswith('P_'))
        version = model.elements(data, 'Version')[0][0]
        open(os.path.join(data, 'zz_gone.cub'), 'wb').write(cub.write(cub.Cube(
            'zz_gone', [('Product', 1), ('Version', 1)], [1, 2], [[(other, 1)], [(version, 1)]], [((1, 1), 5.0)])))
        assert 'Total_Products' in stay and 'P_CITY_1' in stay and 'L_MTB' not in stay, sorted(stay)[:5]
        expect_error(ValueError, lambda: model.keep_elements(data, 'Product', [], force=True))  # nothing found must not empty it
        model.keep_elements(data, 'Product', ['L_CITY'], force=True)
        assert {n for n, _, _ in model.elements(data, 'Product')} == stay
        c = cub.read(open(os.path.join(data, 'Price.cub'), 'rb').read())
        j = [d for d, _ in c.dims].index('Product')
        assert c.cells and {model._plain(n) for n, _ in c.tables[j]} & products <= stay  # cubes also keep stale names the .dim lost long ago
        raw = open(os.path.join(data, 'zz_gone.cub'), 'rb').read()
        assert raw == cub.write(cub.Cube('zz_gone', [('Product', 1), ('Version', 1)], [1, 2], [[], []], [])), cub.read(raw)
        print(f'ok: keep_elements left {len(stay)} products')
        # text cells cut out at their mark, also with texts across piece ends, as the parser reads them
        for p in glob.glob(os.path.join(glob.escape(data), '*.cub')):
            want = {v for _, v in cub.cells(p) if isinstance(v, str)}
            assert set().union(*cub.texts(p)) == want == set().union(*cub.texts(p, chunk=16)), p
        print(f'ok: rename touched {len(renamed)} files, delete touched {len(deleted)} files and removed {lost} cells, '
              f'{n_cubes} cubes compared by name, text rename of {used!r} touched {len(files)} files')
