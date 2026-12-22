"""Server proof for tm1files.model: change a fresh work copy, let the verifier load it,
compare what it returns with the original files and with its own answers before the change,
then let it save and compare its files with ours.

    prlimit --as=2000000000 python3 tests/server_check.py
"""
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import verifier as v  # noqa: E402
from tm1files import cub, model, run  # noqa: E402

DIM, OLD, NEW, GONE = 'VW_Kunde', 'K_DE_0050', 'KUNDE_UMBENANNT_0050', 'K_DE_0051'
CUBE = 'VW_Konditionen'
# accounts that rules, a process and views mention: a leaf and a consolidation
ACCOUNTS = {'1800': 'KONTO_1800_NEU', 'JE': 'JAHRESERGEBNIS_NEU', '6000': 'KONTO_6000_NEU'}  # 6000: value of attribute Konto_Brutto, read by rules with ATTRS
failed = []


def check(label, ok, detail=''):
    print(('ok   ' if ok else 'FAIL ') + label, detail)
    if not ok:
        failed.append(label)


def file_cells(path, member):
    c = cub.read(open(path, 'rb').read())
    j = [d for d, _ in c.dims].index(DIM)
    nm = [{i: n for n, i in t} for t in c.tables]
    return {tuple(nm[q][x] for q, x in enumerate(co) if q != j): val for co, val in c.cells if nm[j][co[j]] == member}


def same(a, b):
    return sum(1 for k, x in a.items() if k in b and (x == b[k] or (not isinstance(x, str) and abs(x - b[k]) < 1e-6 * max(1, abs(x)))))


def problems(errors):
    return [e for e in errors if 'Performance Monitor' not in e]


# first run: customers renamed and deleted; cube data must match the original files by name
v.reset()
orig = os.path.join(v.SRC, CUBE + '.cub')
model.rename_elements(v.DATA, DIM, {OLD: NEW})
model.delete_elements(v.DATA, DIM, [GONE])
randomized = model.randomize_cube(v.DATA, 'VW_Absatz', seed='server-check')
errors = problems(v.start())
check('copy with renamed and deleted customers starts clean', not errors, errors[:3])
for member in ('K_DE_0049', 'K_AT_0002'):
    want, got = file_cells(os.path.join(v.DATA, 'VW_Absatz.cub'), member), v.cells('VW_Absatz', DIM, member)
    check(f'{member}: randomized cells of VW_Absatz equal on server', same(want, got) == len(want) > 0, f'{same(want, got)}/{len(want)} of {randomized} randomized')
for member, source in ((NEW, OLD), ('K_DE_0049', 'K_DE_0049'), ('K_DE_0052', 'K_DE_0052'), ('K_NL_0100', 'K_NL_0100')):
    want, got = file_cells(orig, source), v.cells(CUBE, DIM, member)
    check(f'{member}: stored cells equal on server', same(want, got) == len(want) > 0, f'{same(want, got)}/{len(want)}')
for member in (OLD, GONE):
    try:
        v.cells(CUBE, DIM, member)
        check(f'{member} unknown to server', False)
    except LookupError:
        check(f'{member} unknown to server', True)
before = {a: v.cells('VW_Finanzen', 'VW_Konto', a) for a in ACCOUNTS}
check('accounts have values before their rename', all(before.values()), {a: len(c) for a, c in before.items()})
v.stop()

# second run: accounts that rules mention renamed; everything the rules compute must stay as it was
model.rename_elements(v.DATA, 'VW_Konto', ACCOUNTS)
errors = problems(v.start())
check('copy with renamed accounts starts clean', not errors, errors[:3])
for a, new in ACCOUNTS.items():
    got = v.cells('VW_Finanzen', 'VW_Konto', new)
    check(f'{a} -> {new}: rule results as before', len(got) == len(before[a]) == same(before[a], got), f'{same(before[a], got)}/{len(before[a])}')
r = v.rest("Dimensions('VW_Kostenstelle')/Hierarchies('VW_Kostenstelle')/Elements('KS_GF')?$select=Attributes").get('Attributes', {})
check('attribute pointing to a renamed account follows', r.get('Konto_Brutto') == 'KONTO_6000_NEU', r.get('Konto_Brutto'))

# let the server rewrite two cubes: one plain, one with hierarchy entries and consolidations in its element table
with tempfile.TemporaryDirectory() as tmp:
    names = (CUBE, '}ElementAttributes_VW_Kunde')
    for n in names:
        shutil.copyfile(os.path.join(v.DATA, n + '.cub'), os.path.join(tmp, n))
    key = next(iter(file_cells(orig, 'K_DE_0052').items()))
    v.ti("CellPutN(%r, '%s', '%s', '%s', 'K_DE_0052', '%s'); AttrPutS('Probe', 'VW_Kunde', 'K_DE_0052', 'Description'); SaveDataAll;" % (key[1] + 1, CUBE, key[0][0], key[0][1], key[0][2]))
    for n in names:
        mine, server = open(os.path.join(tmp, n), 'rb').read(), open(os.path.join(v.DATA, n + '.cub'), 'rb').read()
        ours, theirs = cub.read(mine), cub.read(server)
        diff = sum(1 for a, b in zip(ours.cells, theirs.cells) if a != b) + abs(len(ours.cells) - len(theirs.cells))
        check(f'{n}: server file equals ours except the one cell changed to force the save',
              mine != server and ours.dims == theirs.dims and ours.tables == theirs.tables and diff == 1, f'cells differing {diff}')
v.stop()

# third run: sizing. All Austrian customers gone (their consolidations stay without children), one cube emptied, one year cleared
v.reset()
open(os.path.join(v.DATA, run.MARKER), 'w').write('server check\n')  # every run target carries it
model.delete_elements(v.DATA, DIM, run.matching(v.DATA, DIM, 'K_AT_.*'))
model.delete_cells(v.DATA, CUBE)
model.delete_cells(v.DATA, 'VW_Absatz', {'VW_Periode': ['GJ2024']})
# consolidations: one with children that have another parent, one emptied in hierarchy KAM
model.delete_elements(v.DATA, DIM, ['KR_DE_DIREKT', 'KAM_KAM_05'])
errors = problems(v.start())
check('sized copy starts clean', not errors, errors[:3])
r = v.rest(f"Dimensions('{DIM}')/Hierarchies('{DIM}')/Elements('KL_DE')?$expand=Components($select=Name)")
check('deleted consolidation gone from its parent', r.get('Components') and 'KR_DE_DIREKT' not in [c['Name'] for c in r['Components']], r.get('Components'))
for h, e in ((DIM, 'KR_DE_DIREKT'), ('KAM', 'KAM_KAM_05')):
    check(f'{e} unknown to server', 'error' in v.rest(f"Dimensions('{DIM}')/Hierarchies('{h}')/Elements('{e}')"))
r = v.rest(f"Dimensions('{DIM}')/Hierarchies('{DIM}')/Elements('WEB_DE')?$expand=Parents($select=Name)")
check('child keeps its other parent', [p['Name'] for p in r.get('Parents', [])] == ['TK_KANAL_ONLINE'], r.get('Parents'))
r = v.rest(f"Dimensions('{DIM}')/Hierarchies('{DIM}')/Elements('WEB_DE')?$select=Attributes/Region")
check('attribute naming the deleted consolidation is empty', r.get('Attributes', {}).get('Region') in ('', None), r)  # REST gives null for an empty text attribute
want, got = file_cells(os.path.join(v.DATA, 'VW_Absatz.cub'), 'WEB_DE'), v.cells('VW_Absatz', DIM, 'WEB_DE')
check('child of deleted consolidation keeps its stored cells', want and same(want, got) == len(want), f'{same(want, got)}/{len(want)}')
r = v.rest(f"Dimensions('{DIM}')/Hierarchies('{DIM}')/Elements('KR_AT_WEST')?$select=Type&$expand=Components($select=Name)")
check('consolidation without children stays a consolidation', r.get('Type') == 'Consolidated' and r.get('Components') == [], r)
check(f'{CUBE} emptied', not v.cells(CUBE, DIM, 'K_DE_0049'))
want, got = file_cells(os.path.join(v.DATA, 'VW_Absatz.cub'), 'K_DE_0049'), v.cells('VW_Absatz', DIM, 'K_DE_0049')
y2024 = [k for k in got if any(x.startswith('2024-') for x in k)]
check('VW_Absatz: stored cells as in our file', same(want, got) == len(want) > 0, f'{same(want, got)}/{len(want)}, with rule values {len(got)}')
check('VW_Absatz: no 2024 on server', not y2024, y2024[:3])
v.stop()

# fourth run: anonymized customers (aliases default to the new name) and staff names, all users but two deleted; rules must compute as before
v.reset()
errors = problems(v.start())
before = {a: v.cells('VW_Finanzen', 'VW_Konto', a) for a in ACCOUNTS}
groups = {u['Name']: sorted(g['Name'] for g in u['Groups']) for u in v.rest('Users?$select=Name&$expand=Groups($select=Name)')['value']}
v.stop()
KEPT = 'demo_cfo'  # has a private folder, as has demo_kam_1
customers = run.matching(v.DATA, DIM, 'K_.*', leaves=False)
model.anonymize_elements(v.DATA, DIM, customers, 'KUNDE_{n:04d}')
# staff leaves only: rules build consolidation names such as 'MG_' | !VW_Gesellschaft
model.anonymize_elements(v.DATA, 'VW_Mitarbeiter', run.matching(v.DATA, 'VW_Mitarbeiter', 'MA_.*'), 'MA_{n:04d}', {'Name': 'Mitarbeiter {n}'})
DELETED = [n for n, _, _ in model.elements(v.DATA, '}Clients') if n not in ('Admin', KEPT)]
check('private folders before deleting users', all(os.path.isdir(os.path.join(v.DATA, u)) for u in (KEPT, 'demo_kam_1')))
model.delete_clients(v.DATA, keep=['Admin', KEPT])
errors = problems(v.start())
check('anonymized copy starts clean', not errors, errors[:3])
for a in ACCOUNTS:
    got = v.cells('VW_Finanzen', 'VW_Konto', a)
    check(f'{a}: rule results as before anonymizing', len(got) == len(before[a]) == same(before[a], got), f'{same(before[a], got)}/{len(before[a])}')
first = customers.index('K_DE_0049') + 1
want, got = file_cells(orig, 'K_DE_0049'), v.cells(CUBE, DIM, f'KUNDE_{first:04d}')
check(f'K_DE_0049 -> KUNDE_{first:04d}: stored cells equal on server', same(want, got) == len(want) > 0, f'{same(want, got)}/{len(want)}')
r = v.rest(f"Dimensions('{DIM}')/Hierarchies('{DIM}')/Elements('KUNDE_{first:04d}')?$select=Attributes")
check('aliases carry the new name', r.get('Attributes', {}).get('Description') == f'KUNDE_{first:04d}', r.get('Attributes', {}).get('Description'))
r = [v.rest(f"Dimensions('VW_Mitarbeiter')/Hierarchies('VW_Mitarbeiter')/Elements('MA_000{i}')?$select=Attributes").get('Attributes', {}).get('Name') for i in (1, 2)]
check('staff names replaced', r == ['Mitarbeiter 1', 'Mitarbeiter 2'], r)
users = [u['Name'] for u in v.rest('Users?$select=Name')['value']]
check('only the kept users are left', sorted(users) == sorted(['Admin', KEPT]) and len(DELETED) > 2, users)
after = {u['Name']: sorted(g['Name'] for g in u['Groups']) for u in v.rest('Users?$select=Name&$expand=Groups($select=Name)')['value']}
check('kept users keep their groups', after == {u: groups[u] for u in ('Admin', KEPT)}, after)
folders = {f.lower() for f in os.listdir(v.DATA) if os.path.isdir(os.path.join(v.DATA, f))}
check('private folders of deleted users removed, the kept one stays', KEPT.lower() in folders and not folders & {d.lower() for d in DELETED})
import subprocess  # noqa: E402
me = subprocess.run(['curl.exe', '-sk', '-u', 'Admin:', v.URL + 'ActiveUser?$select=Name'], capture_output=True, text=True).stdout
check('Admin logs in', '"Admin"' in me, me[:200])
code = subprocess.run(['curl.exe', '-sk', '-o', 'NUL', '-w', '%{http_code}', '-u', f'{DELETED[0]}:', v.URL + 'ActiveUser'], capture_output=True, text=True).stdout
check(f'{DELETED[0]} cannot log in', code == '401', code)
v.stop()

# sixth run: whole cubes deleted, one unmentioned, two that processes name (force); their own dimensions go with them
v.reset()
model.delete_cube(v.DATA, 'zz_perf')
for c in ('VW_Absatz_Kommentar', 'VW_Saisonkurve'):
    model.delete_cube(v.DATA, c, force=True)
errors = problems(v.start())
check('copy without three cubes starts clean', not errors, errors[:3])
cubes = {c['Name'] for c in v.rest('Cubes?$select=Name')['value']}
dims = {d['Name'] for d in v.rest('Dimensions?$select=Name')['value']}
check('deleted cubes unknown to server', cubes and not cubes & {'zz_perf', 'VW_Absatz_Kommentar', 'VW_Saisonkurve', '}CellSecurity_VW_Saisonkurve'}, sorted(cubes)[:5])
check('their own dimensions gone, shared ones stay', dims and not dims & {'zz_perf_d3', 'VW_Kommentar_Kennzahl', 'VW_Saison_Kennzahl'} and {'VW_Kunde', 'VW_Version'} <= dims)
for a in ACCOUNTS:
    got = v.cells('VW_Finanzen', 'VW_Konto', a)
    check(f'{a}: rule results as before deleting cubes', len(got) == len(before[a]) == same(before[a], got), f'{same(before[a], got)}/{len(before[a])}')
want, got = file_cells(orig, 'K_DE_0049'), v.cells(CUBE, DIM, 'K_DE_0049')
check(f'{CUBE}: stored cells untouched', same(want, got) == len(want) > 0, f'{same(want, got)}/{len(want)}')
v.stop()

# seventh run: subsets, a view and processes reading them. The server drops a name it does not know without
# any message and never rewrites these files, so rename and delete have to follow (text.follow_lists)
v.reset()
errors = problems(v.start())
H = "Dimensions('%s')/Hierarchies('%s')"
K = H % (DIM, DIM)
three = [OLD, GONE, 'K_DE_0052']
binds = [f"{K}/Elements('{n}')" for n in three]
v.rest(K + '/Subsets', {'Name': 't_static', 'Elements@odata.bind': binds})
v.rest(K + '/Subsets', {'Name': 't_mdx', 'Expression': '{' + ','.join(f'[{DIM}].[{n}]' for n in three) + '}'})
v.rest(K + '/Subsets', {'Name': 't_children', 'Expression': '{[%s].[KR_DE_DIREKT].Children}' % DIM})
KAM = H % (DIM, 'KAM')  # subsets of another hierarchy lie in `<dimension>}hiers/<hierarchy>}subs`
v.rest(KAM + '/Subsets', {'Name': 't_kam', 'Elements@odata.bind': [f"{KAM}/Elements('{n}')" for n in three]})
titles = []
for d in ('VW_Version', 'VW_Konditionen_Kennzahl'):
    e = f"{H % (d, d)}/Elements('{v.rest(H % (d, d) + '/Elements?$select=Name&$filter=Type%20eq%201&$top=1')['value'][0]['Name']}')"
    titles.append({'Subset': {'Hierarchy@odata.bind': H % (d, d), 'Elements@odata.bind': [e]}, 'Selected@odata.bind': e})
periods = {'Subset': {'Hierarchy@odata.bind': H % ('VW_Periode', 'VW_Periode'), 'Expression': '{TM1FILTERBYLEVEL(TM1SUBSETALL([VW_Periode]),0)}'}}
v.rest(f"Cubes('{CUBE}')/Views", {'@odata.type': 'ibm.tm1.api.v1.NativeView', 'Name': 't_view', 'Titles': titles,
                                  'Columns': [{'Subset@odata.bind': K + "/Subsets('t_static')"}], 'Rows': [periods]})
v.rest(f"Cubes('{CUBE}')/Views", {'@odata.type': 'ibm.tm1.api.v1.NativeView', 'Name': 't_title', 'Rows': [periods],
                                  'Columns': [{'Subset': {'Hierarchy@odata.bind': H % (('VW_Konditionen_Kennzahl',) * 2), 'Expression': '{TM1SUBSETALL([VW_Konditionen_Kennzahl])}'}}],
                                  'Titles': [titles[0], {'Subset': {'Hierarchy@odata.bind': K, 'Elements@odata.bind': binds}, 'Selected@odata.bind': binds[0]}]})
GEN = '#****Begin: Generated Statements***\r\n#****End: Generated Statements****\r\n'
for name, source, variables in (
        ('t_p_view', {'Type': 'TM1CubeView', 'dataSourceNameForServer': CUBE, 'dataSourceNameForClient': CUBE, 'view': 't_view'}, ['vVersion', 'vPeriode', 'vEl', 'vKz', 'vValue']),
        ('t_p_sub', {'Type': 'TM1DimensionSubset', 'dataSourceNameForServer': DIM, 'dataSourceNameForClient': DIM, 'subset': 't_static'}, ['vEl'])):
    v.rest('Processes', {'Name': name, 'PrologProcedure': GEN, 'MetadataProcedure': GEN, 'EpilogProcedure': GEN, 'DataSource': source,
                         'DataProcedure': GEN + f"ASCIIOutput(GetProcessErrorFileDirectory | '..\\data\\{name}.out', vEl);\r\n",
                         'Variables': [{'Name': n, 'Type': 'Numeric' if n == 'vValue' else 'String', 'Position': i + 1, 'StartByte': 0, 'EndByte': 0} for i, n in enumerate(variables)]})


def records(process):
    out = os.path.join(v.DATA, process + '.out')
    if os.path.exists(out):
        os.remove(out)
    v.rest(f"Processes('{process}')/tm1.ExecuteWithReturn", {})
    return open(out).read().replace('"', '').split() if os.path.exists(out) else []


def members(subset, hierarchy=None):
    return [e['Name'] for e in v.rest((hierarchy or K) + f"/Subsets('{subset}')/Elements?$select=Name").get('value', [])]


check('subsets, view and processes set up', members('t_static') == members('t_mdx') == members('t_kam', KAM) == three and len(members('t_children')) == 3
      and len(records('t_p_view')) == 216 and records('t_p_sub') == three, (members('t_static'), members('t_mdx'), members('t_children')))
v.ti('SaveDataAll;')
v.stop()
model.rename_elements(v.DATA, DIM, {OLD: NEW})
model.delete_elements(v.DATA, DIM, [GONE, 'KR_DE_DIREKT'])
errors = problems(v.start())
check('copy with followed subsets and views starts clean', not errors, errors[:3])
two = [NEW, 'K_DE_0052']
check('static subset: renamed customer stays, deleted one gone', members('t_static') == two, members('t_static'))
check('MDX subset: renamed customer stays, the server drops the deleted one', members('t_mdx') == two, members('t_mdx'))
check('subset of hierarchy KAM follows too', members('t_kam', KAM) == two, members('t_kam', KAM))
check('MDX over a deleted consolidation is empty, without an error', members('t_children') == [], members('t_children'))
got = records('t_p_view')
check('process reading the view gets both customers', len(got) == 144 and sorted(set(got)) == sorted(two), (len(got), sorted(set(got))))
check('process reading the subset gets both customers', records('t_p_sub') == two)
r = v.rest(f"Cubes('{CUBE}')/Views('t_title')/tm1.Execute?$expand=Axes($expand=Tuples($expand=Members($select=Name)))", {})
check('title of the view follows the rename', NEW in [m['Name'] for t in r.get('Axes', [{}])[-1].get('Tuples', []) for m in t['Members']], str(r)[:200])
left = [f for d in (DIM + '}subs', CUBE + '}vues') for f in os.listdir(os.path.join(v.DATA, d)) if OLD.encode() in open(os.path.join(v.DATA, d, f), 'rb').read()]
check('no file of them names the renamed customer', not left, left)
v.stop()

# fifth run: the demo run file as a whole, with its chores and its tm1s.cfg
spec = {
 "steps": [
  {
   "step": "delete_elements",
   "dimension": "VW_Kunde",
   "match": "K_AT_.*"
  },
  {
   "step": "delete_cells",
   "cube": "VW_Absatz",
   "where": {
    "VW_Periode": [
     "GJ2024"
    ]
   }
  },
  {
   "step": "delete_cells",
   "cube": "VW_Konditionen"
  },
  {
   "step": "anonymize_elements",
   "dimension": "VW_Kunde",
   "match": "K_.*",
   "pattern": "KUNDE_{n:04d}",
   "seed": "demo"
  },
  {
   "step": "anonymize_elements",
   "dimension": "VW_Mitarbeiter",
   "match": "MA_.*",
   "pattern": "MA_{n:04d}",
   "attributes": {
    "Name": "Mitarbeiter {n}"
   }
  },
  {
   "step": "delete_clients",
   "keep": [
    "Admin"
   ]
  },
  {
   "step": "anonymize_attribute",
   "dimension": "VW_Kostenstelle",
   "attribute": "Verantwortlicher",
   "pattern": "Person {n}"
  },
  {
   "step": "anonymize_attribute",
   "dimension": "VW_Komponente",
   "attribute": "Lieferant",
   "pattern": "Lieferant {n}"
  },
  {
   "step": "randomize_cube",
   "cube": "VW_Absatz",
   "seed": "demo",
   "spread": 0.3
  },
  {
   "step": "remove_feeders"
  }
 ],
 "cfg": {
  "ServerName": "velowerk_dev",
  "PortNumber": "12011",
  "HTTPPortNumber": "8026",
  "DataBaseDirectory": "C:\\TM1\\velowerk_dev\\data",
  "LoggingDirectory": "C:\\TM1\\velowerk_dev\\logs",
  "AuditLogOn": "F",
  "PerformanceMonitorOn": "F"
 },
 "rewrite_paths": True
}
spec['source'] = v.SRC
cfg = os.path.join(v.WORK, 'tm1s.cfg')
with tempfile.TemporaryDirectory() as tmp:
    spec['target'] = os.path.join(tmp, 'velowerk_dev', 'data')
    # the server starts with this tm1s.cfg, so its folders are the verifier's, not the run file's examples
    spec['cfg'].update(DataBaseDirectory=v.WIN + '\\data', LoggingDirectory=v.WIN + '\\logs')
    run.run(spec, log=lambda _: None)
    shutil.rmtree(v.DATA)
    shutil.copytree(spec['target'], v.DATA, copy_function=shutil.copyfile)
    v.admin_without_password()
    shutil.copyfile(cfg, os.path.join(tmp, 'verifier.cfg'))
    shutil.copyfile(os.path.join(tmp, 'velowerk_dev', 'tm1s.cfg'), cfg)
    try:
        errors = problems(v.start())
        check('demo run starts clean with its own tm1s.cfg', not errors, errors[:3])
        check('demo run: server name from the run file', v.rest('Configuration/ServerName').get('value') == 'velowerk_dev')
        chores = v.rest('Chores?$select=Name,Active')['value']
        check('demo run: all chores inactive', chores and not any(c['Active'] for c in chores), chores)
        try:
            v.cells('VW_Absatz', DIM, 'K_AT_0001')
            check('demo run: deleted customer unknown', False)
        except LookupError:
            check('demo run: deleted customer unknown', True)
        step = next(s for s in spec['steps'] if s['step'] == 'anonymize_elements' and s['dimension'] == DIM)
        left = [n for n in run.matching(v.SRC, DIM, step['match'], leaves=False) if not n.startswith('K_AT_')]
        new = model._numbering(left, step['pattern'], step.get('seed'))['K_DE_0049']
        got = v.cells('VW_Absatz', DIM, new)
        check(f'demo run: K_DE_0049 is {new}, has values, none in 2024', got and not any(x.startswith('2024-') for k in got for x in k), len(got))
        r = v.rest("Processes('VW.Data.Load')?$select=DataSource").get('DataSource', {})
        check('demo run: process reads from the dev folder', r.get('dataSourceNameForServer') == v.WIN + r'\import\_leer.csv', r.get('dataSourceNameForServer'))
        r = v.rest("Dimensions('VW_Kostenstelle')/Hierarchies('VW_Kostenstelle')/Elements('KS_GF')?$select=Attributes").get('Attributes', {})
        check('demo run: person in charge replaced', r.get('Verantwortlicher', '').startswith('Person '), r.get('Verantwortlicher'))
        users = [u['Name'] for u in v.rest('Users?$select=Name')['value']]
        check('demo run: only Admin left', users == ['Admin'], users)
    finally:
        v.stop()
        shutil.copyfile(os.path.join(tmp, 'verifier.cfg'), cfg)

# dim_only: only 2026 kept in VW_Jahr, cubes untouched; in memory the server holds what a full delete leaves
with tempfile.TemporaryDirectory() as tmp:
    step = {'step': 'keep_elements', 'dimension': 'VW_Jahr', 'names': ['2026'], 'force': True}
    for name, extra in (('full', {}), ('dim', {'dim_only': True})):
        run.run({'source': v.SRC, 'target': os.path.join(tmp, name, 'data'), 'steps': [{**step, **extra}]}, log=lambda _: None)
    v.reset()
    shutil.rmtree(v.DATA)
    shutil.copytree(os.path.join(tmp, 'dim', 'data'), v.DATA)
    v.admin_without_password()
    cubes = [os.path.basename(p) for p in model._cubes_with(v.DATA, 'VW_Jahr')]
    check('dim_only: cubes untouched by the run', all(open(os.path.join(v.SRC, n), 'rb').read() == open(os.path.join(v.DATA, n), 'rb').read() for n in cubes))
    errors = problems(v.start())
    check('dim_only copy starts clean', not errors, errors[:3])
    c = cub.read(open(os.path.join(tmp, 'full', 'data', 'VW_Preis.cub'), 'rb').read())
    nm = [{i: n for n, i in t} for t in c.tables]
    want = {tuple(nm[q][x] for q, x in enumerate(co) if q != 1): val for co, val in c.cells}
    got = v.cells('VW_Preis', 'VW_Jahr', '2026')
    check('dim_only: VW_Preis on the server as after a full delete', got == want and len(want) > 0, f'{same(want, got)}/{len(want)}, server {len(got)}')
    try:
        v.cells('VW_Preis', 'VW_Jahr', '2025')
        check('dim_only: 2025 unknown to server', False)
    except LookupError:
        check('dim_only: 2025 unknown to server', True)
    v.stop()
print('FAILED: ' + ', '.join(failed) if failed else 'all checks passed')
sys.exit(1 if failed else 0)
