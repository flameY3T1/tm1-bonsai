"""A small synthetic TM1 v11 model, written with tm1files' own writers, for the tests.

    python3 tests/fixture.py <folder>     # writes <folder>/data and <folder>/tm1s.cfg

It holds one of each thing the tests need: a dimension with a second hierarchy and an
element under two parents, attribute cubes with an alias, a text attribute that names
an element and free-text person names, element names in a rule, a process and a view,
a name that two dimensions share, a process that lists cubes in one string, control
cubes and dimensions, users with passwords, a chore, server backups, a tm1s.cfg and
processes with fixed paths into the server folder.

It proves the logic of tm1files, not the file format: the files come from the same
writers the tool uses. The format is proven by tests/roundtrip.py on real models.
"""
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tm1files import cub, dim  # noqa: E402

SERVER = r'C:\TM1\demo'  # the parent of DataBaseDirectory in tm1s.cfg; processes name folders below it

CUSTOMERS_DE = [f'C_DE_{i:04d}' for i in range(1, 61)]
CUSTOMERS_AT = [f'C_AT_{i:04d}' for i in range(1, 21)]
PERIODS = [f'{y}-{m:02d}' for y in (2024, 2025) for m in range(1, 13)]
PRODUCTS = {'L_CITY': ['P_CITY_1', 'P_CITY_2', 'P_CITY_3'], 'L_MTB': ['P_MTB_1', 'P_MTB_2', 'P_MTB_3']}
VERSIONS = ['ACTUAL', 'PLAN', 'FC_CURRENT']
ACCOUNTS = ['0100', '1200', '1800', '4000', '4100']
STAFF = [f'ST_{i:03d}' for i in range(1, 13)]
PEOPLE = ['Anna Berg', 'Tom Weber', 'Lena Koch', 'Jonas Wolf', 'Mia Lang', 'Paul Brandt']
USERS = ['anna.berg', 'tom.weber', 'lena.koch']
GROUPS = ['ADMIN', 'DataAdmin', 'Sales']
CHANNEL_CHILD = 'WEB_DE'  # a customer under two parents: CR_DE_DIRECT and CH_ONLINE


class Dimension:
    """Elements in file order with their children, written as .dim."""

    def __init__(self, name):
        self.name, self.els = name, []

    def add(self, name, kind='n', children=()):
        self.els.append((name, kind, list(children)))
        return self

    def names(self):
        return [n for n, _, _ in self.els]

    def to_dim(self, name=None):
        index = {n: i for i, n in enumerate(self.names())}
        return dim.Dim(name or self.name, [dim.Element(n, k, [(index[c], 1.0) for c in kids]) for n, k, kids in self.els])


def _text(path, lines):
    """A TM1 text file: UTF-8 with BOM, CRLF."""
    with open(path, 'wb') as f:
        f.write(b'\xef\xbb\xbf' + '\r\n'.join(lines).encode('utf-8') + b'\r\n')


def _put_cube(data, name, dims, cells, tables=None):
    """dims: [(dimension name, element names in their cube index order)]; cells: {name tuple: value}.
    tables: element names per dimension that the cube's tables list (default: those of dims)."""
    tables = tables or [names for _, names in dims]
    index = [{n: i for i, n in enumerate(names, 1)} for _, names in dims]
    c = cub.Cube(name, [(d, len(names)) for d, names in dims], list(range(1, len(dims) + 1)),
                 [[(n, index[j][n]) for n in t] for j, t in enumerate(tables)],
                 sorted((tuple(index[j][n] for j, n in enumerate(k)), v) for k, v in cells.items()))
    with open(os.path.join(data, name + '.cub'), 'wb') as f:
        f.write(cub.write(c))


def _put_dim(data, d, folder=None, name=None):
    path = os.path.join(data, folder or '', (name or d.name) + '.dim')
    with open(path, 'wb') as f:
        f.write(dim.write(d.to_dim(name)))
    return path


def build(folder):
    """Write the model into folder/data, its tm1s.cfg into folder. Returns the data path."""
    rnd = random.Random(1)
    data = os.path.join(folder, 'data')
    os.makedirs(data)

    customer = Dimension('Customer')
    customer.add('Total_Customers', 'c', ['CR_DE', 'CR_AT'])
    customer.add('CR_DE', 'c', ['CR_DE_NORTH', 'CR_DE_SOUTH', 'CR_DE_DIRECT'])
    customer.add('CR_DE_NORTH', 'c', CUSTOMERS_DE[:30])
    customer.add('CR_DE_SOUTH', 'c', CUSTOMERS_DE[30:])
    customer.add('CR_DE_DIRECT', 'c', [CHANNEL_CHILD])
    customer.add('CR_AT', 'c', CUSTOMERS_AT)
    customer.add('CH_ONLINE', 'c', [CHANNEL_CHILD])
    for n in CUSTOMERS_DE + CUSTOMERS_AT + [CHANNEL_CHILD]:
        customer.add(n)
    # second hierarchy: key accounts, consolidations of its own over shared leaves
    kam = Dimension('KAM')
    kam_groups = {f'KAM_{i:02d}': CUSTOMERS_DE[(i - 1) * 15:i * 15] for i in range(1, 5)}
    kam.add('KAM_ALL', 'c', list(kam_groups))
    for g, kids in kam_groups.items():
        kam.add(g, 'c', kids)
    for n in sorted({c for kids in kam_groups.values() for c in kids}, key=customer.names().index):
        kam.add(n)

    product = Dimension('Product').add('Total_Products', 'c', list(PRODUCTS))
    for line, kids in PRODUCTS.items():
        product.add(line, 'c', kids)
    for kids in PRODUCTS.values():
        for n in kids:
            product.add(n)
    period = Dimension('Period').add('Y2024', 'c', PERIODS[:12]).add('Y2025', 'c', PERIODS[12:])
    for n in PERIODS:
        period.add(n)
    version = Dimension('Version')
    for n in VERSIONS:
        version.add(n)
    measure = Dimension('SalesMeasure').add('Qty').add('Revenue')
    comment = Dimension('CommentMeasure').add('Comment', 's').add('Author', 's')
    account = Dimension('Account').add('JE', 'c', ['4000', '4100']).add('Total', 'c', ['0100', '1200', '1800', 'JE'])
    for n in ACCOUNTS:
        account.add(n)
    currency = Dimension('Currency').add('EUR').add('CHF')
    report_currency = Dimension('ReportCurrency').add('EUR').add('USD')  # EUR in two dimensions, and in a rule
    staff = Dimension('Staff').add('Total_Staff', 'c', STAFF)
    for n in STAFF:
        staff.add(n)
    cost_center = Dimension('CostCenter')
    for i in range(6):
        cost_center.add(f'CC_{100 + i}')
    season = Dimension('SeasonMeasure').add('Factor')  # used by the Season cube only
    zz1, zz2 = Dimension('zz_d1').add('a').add('b'), Dimension('zz_d2').add('x')

    biz = [customer, product, period, version, measure, comment, account, currency, report_currency, staff, cost_center, season, zz1, zz2]
    for d in biz:
        _put_dim(data, d)
    os.makedirs(os.path.join(data, 'Customer}hiers'))
    _put_dim(data, kam, 'Customer}hiers')
    # the server's timestamped backups keep old names
    for p in (os.path.join(data, 'Customer.dim'), os.path.join(data, 'Customer}hiers', 'KAM.dim')):
        with open(p, 'rb') as f, open(p + '.20261003062946', 'wb') as g:
            g.write(f.read())
    _text(os.path.join(data, 'Sales.feeders'), [''])  # stored feeders (PersistentFeeders=T), content not modelled

    # cube element tables: leaves in .dim order (index = position from 1), hierarchy-own elements after them
    def numbered(d, extra=()):
        """(dimension name, names by index): index = .dim position, then extra names."""
        return d.name, d.names() + list(extra)

    cust_n = numbered(customer, ['KAM\t' + n for n in ['KAM_ALL'] + list(kam_groups)])
    sales_customers = CUSTOMERS_DE + CUSTOMERS_AT + [CHANNEL_CHILD]
    cells = {}
    for v in VERSIONS:
        for p in PERIODS if v == 'ACTUAL' else PERIODS[12:]:  # plan and forecast for 2025 only
            for c in sales_customers:
                for pr in [x for kids in PRODUCTS.values() for x in kids]:
                    if rnd.random() < 0.6:
                        cells[(v, p, c, pr, 'Qty')] = float(rnd.randint(1, 400))
                        cells[(v, p, c, pr, 'Revenue')] = round(rnd.uniform(100, 90000), 2)
    dims = [numbered(version), numbered(period), cust_n, numbered(product), numbered(measure)]
    leaf_tables = [VERSIONS, PERIODS, sales_customers, [x for kids in PRODUCTS.values() for x in kids], ['Qty', 'Revenue']]
    _put_cube(data, 'Sales', dims, cells, leaf_tables)

    comments = {}
    for c in sales_customers[::7]:
        comments[('PLAN', '2025-01', c, 'Comment')] = f'call back, note {len(comments)}'
        comments[('PLAN', '2025-01', c, 'Author')] = USERS[len(comments) % len(USERS)]
    _put_cube(data, 'SalesComment', [numbered(version), numbered(period), cust_n, numbered(comment)], comments,
              [VERSIONS, PERIODS, sales_customers, ['Comment', 'Author']])

    terms = {(c, pr, 'Revenue'): round(rnd.uniform(0.01, 0.2), 4) for c in sales_customers for pr in PRODUCTS['L_CITY'] + PRODUCTS['L_MTB'] if rnd.random() < 0.8}
    _put_cube(data, 'Terms', [cust_n, numbered(product), numbered(measure)], terms, [sales_customers, leaf_tables[3], ['Qty', 'Revenue']])

    # a price cube whose table still lists a product the .dim lost long ago
    prod_n = numbered(product, ['P_OLD'])
    prices = {(pr, p): float(rnd.randint(300, 3000)) for pr in leaf_tables[3] + ['P_OLD'] for p in PERIODS}
    _put_cube(data, 'Price', [prod_n, numbered(period)], prices, [leaf_tables[3] + ['P_OLD'], PERIODS])

    finance = {(v, p, a, cu): round(rnd.uniform(-5000, 5000), 2) for v in VERSIONS for p in PERIODS for a in ACCOUNTS for cu in ('EUR', 'CHF') if rnd.random() < 0.5}
    _put_cube(data, 'Finance', [numbered(version), numbered(period), numbered(account), numbered(currency)], finance,
              [VERSIONS, PERIODS, ACCOUNTS, ['EUR', 'CHF']])
    _put_cube(data, 'Season', [numbered(period), numbered(season)], {(p, 'Factor'): 1 + i / 100 for i, p in enumerate(PERIODS)}, [PERIODS, ['Factor']])
    _put_cube(data, 'zz_scratch', [numbered(zz1), numbered(zz2)], {('a', 'x'): 1.0, ('b', 'x'): 2.0})

    # attributes: an alias, a text attribute that names a consolidation, free-text person names
    def attributes(d, attrs, values, extra=()):
        a = Dimension('}ElementAttributes_' + d.name)
        for n, kind in attrs:
            a.add(n, kind)
        _put_dim(data, a)
        dn, names = numbered(d, extra)
        _put_cube(data, a.name, [(dn, names), (a.name, a.names())], values)

    cust_attr = {(n, 'Caption'): n.replace('C_', 'Customer ') for n in sales_customers}
    cust_attr.update({(n, 'Region'): 'CR_DE_DIRECT' for n in CUSTOMERS_DE[:3]})
    cust_attr.update({('KAM\t' + g, 'Caption'): 'Key account ' + g[-2:] for g in kam_groups})
    attributes(customer, [('Caption', 'a'), ('Region', 'g'), ('Since', 'r')], cust_attr, cust_n[1][len(customer.names()):])
    attributes(staff, [('Name', 'g')], {(n, 'Name'): PEOPLE[i % len(PEOPLE)] + f' {i}' for i, n in enumerate(STAFF)})
    attributes(cost_center, [('Manager', 'g')], {(n, 'Manager'): PEOPLE[i % 3] for i, n in enumerate(cost_center.names())})
    attributes(season, [('Description', 'g')], {('Factor', 'Description'): 'seasonal factor'})

    # control objects: users, groups, cubes, dimensions
    clients = Dimension('}Clients').add('Admin')
    for u in USERS:
        clients.add(u)
    groups = Dimension('}Groups')
    for g in GROUPS:
        groups.add(g)
    perf_clients = Dimension('}PerfClients')
    for u in clients.names():
        perf_clients.add(u)
    client_props = Dimension('}ClientProperties').add('PASSWORD', 's').add('PasswordLastTimeUpdated', 's')
    cube_names = sorted(os.path.basename(p)[:-4] for p in os.listdir(data) if p.endswith('.cub'))
    cubes = Dimension('}Cubes')
    for n in cube_names:
        cubes.add(n)
    perf_cubes = Dimension('}PerfCubes')
    for n in cube_names:
        perf_cubes.add(n)
    dim_names = sorted(os.path.basename(p)[:-4] for p in os.listdir(data) if p.endswith('.dim')) + ['Customer:KAM']
    dimensions = Dimension('}Dimensions')
    for n in dim_names:
        dimensions.add(n)
    cube_props = Dimension('}CubeProperties').add('MEASURES_DIMENSION', 's').add('TIME_DIMENSION', 's')
    dim_props = Dimension('}DimensionProperties').add('FORMAT', 's')
    stats = Dimension('}StatsStatsByCube').add('Number of Stored Views', 'n').add('Memory Used for Input Data', 'n')
    # }Cubes and }Dimensions are not stored as files, the server knows them
    for d in (clients, groups, perf_clients, client_props, perf_cubes, cube_props, dim_props, stats):
        _put_dim(data, d)
    _put_cube(data, '}ClientProperties', [numbered(clients), numbered(client_props)],
              {**{(u, 'PASSWORD'): 'hash-' + u for u in clients.names()}, **{(u, 'PasswordLastTimeUpdated'): '2026-11-01' for u in clients.names()}})
    attributes(clients, [('}TM1_DefaultDisplayValue', 'a')], {(u, '}TM1_DefaultDisplayValue'): u.replace('.', ' ').title() for u in USERS})  # display names
    _put_cube(data, '}ClientGroups', [numbered(clients), numbered(groups)], {('Admin', 'ADMIN'): 'ADMIN', **{(u, 'Sales'): 'Sales' for u in USERS}})
    _put_cube(data, '}CubeProperties', [numbered(cubes), numbered(cube_props)], {(c, 'MEASURES_DIMENSION'): 'x' for c in cube_names})
    _put_cube(data, '}CubeSecurity', [numbered(cubes), numbered(groups)], {(c, 'Sales'): 'READ' for c in cube_names})
    _put_cube(data, '}DimensionProperties', [numbered(dimensions), numbered(dim_props)], {(d, 'FORMAT'): 'b:0.#########G|0|' for d in dim_names})
    _put_cube(data, '}StatsByCube', [numbered(stats), numbered(perf_cubes)], {('Number of Stored Views', c): float(i + 1) for i, c in enumerate(cube_names)})
    # a user's private folder: a subset, a view and a sandbox
    os.makedirs(os.path.join(data, USERS[0], 'Customer}subs'))
    _text(os.path.join(data, USERS[0], 'Customer}subs', 'Mine.sub'), ['284,1', '11,"Customer"'])
    os.makedirs(os.path.join(data, USERS[0], 'Finance}vues'))
    _text(os.path.join(data, USERS[0], 'Finance}vues', 'Mine.vue'), ['390,0'])
    os.makedirs(os.path.join(data, USERS[0], '}sandboxes'))
    _text(os.path.join(data, USERS[0], '}sandboxes', 'sandbox.namemap'), [''])

    # rules, processes, views, a chore
    _text(os.path.join(data, 'Finance.RUX'), [
        "SKIPCHECK;",
        "['1800'] = N: ['1200'] * 0.19;",
        "['4100'] = N: DB('Finance', !Version, !Period, '4000', !Currency) * DB('Season', !Period, 'Factor');",
        "['EUR', '0100'] = N: 1;",
        "FEEDERS;"])
    imp = SERVER + r'\import'
    _text(os.path.join(data, 'Data.Load.pro'), [
        '601,100', '602,"Data.Load"', '562,"CHARACTERDELIMITED"', f'586,"{imp}\\sales.csv"', f'585,"{imp}\\sales.csv"',
        '572,2', f"sDir = '{imp}';", f"sLog = '{SERVER}\\logs\\load.log';"])
    _text(os.path.join(data, 'Version.Copy.pro'), [
        '601,100', '602,"Version.Copy"', '562,"NULL"', '572,2',
        "sCubes = 'Sales,SalesComment,';",  # cubes in a list inside one string
        f"sArchive = '{SERVER}\\archive';"])
    _text(os.path.join(data, 'Season.Load.pro'), [
        '601,100', '602,"Season.Load"', '562,"NULL"', '572,2',
        "CellPutN(1, 'Season', '2025-01', 'Factor');",
        "SubsetCreateByMDX('top', '{[Account].[0100]}');"])
    os.makedirs(os.path.join(data, 'Finance}vues'))
    mdx = 'SELECT {[Account].[1800], [Account].[JE]} ON 0 FROM [Finance]'
    _text(os.path.join(data, 'Finance}vues', 'Overview.xbv'), ['390,1', f'391,{len(mdx.encode())}', mdx])
    # a static and a dynamic subset, and a view with a title on a customer, as the server writes them
    os.makedirs(os.path.join(data, 'Customer}subs'))
    _text(os.path.join(data, 'Customer}subs', 'Key.sub'), [
        '283,100', '284,"Key"', '11,20261205092530', '274,', '18,0', '275,', '278,0', '281,0',
        '270,4', 'C_DE_0050', 'C_DE_0051', 'C_DE_0052', 'C_DE_0060'])
    mdx = '{[Customer].[C_DE_0050],[Customer].[C_DE_0052]}'
    _text(os.path.join(data, 'Customer}subs', 'Top.sub'), [
        '283,100', '284,"Top"', '11,20261205092602', '274,', '18,0', f'275,{len(mdx)}', mdx, '278,0', '281,0', '270,0'])
    os.makedirs(os.path.join(data, 'Customer}hiers', 'KAM}subs'))  # a subset of hierarchy KAM
    _text(os.path.join(data, 'Customer}hiers', 'KAM}subs', 'Mine.sub'), [
        '283,100', '284,"Mine"', '11,20261205092530', '274,', '18,0', '275,', '278,0', '281,0', '270,3', 'KAM_03', 'C_DE_0050', 'C_DE_0051'])
    os.makedirs(os.path.join(data, 'Terms}vues'))
    _text(os.path.join(data, 'Terms}vues', 'ByCustomer.vue'), [
        '389,100', '390,"ByCustomer"', '374,3',
        '7,Customer', '270,3', 'C_DE_0051', 'C_DE_0052', 'C_DE_0060', '274,', '275,', '281,0', '282,',
        '7,Customer', '6,Key',
        '7,Customer', '270,2', 'C_DE_0051', 'C_DE_0060', '274,', '275,', '281,0', '282,',
        '360,1', '7,Product', '270,1', 'Key', '274,', '275,', '281,0', '282,',
        '373,3', '1,C_DE_0051', '1,C_DE_0050', '2,C_DE_0060', '377,2', '270', '7'])  # column widths, not codes
    _text(os.path.join(data, 'Nightly.cho'), ['534,10', '535,"Nightly"', '537,1', '6,"Data.Load"', '533,1'])

    _text(os.path.join(folder, 'tm1s.cfg'), [
        '[TM1S]', 'ServerName=demo', 'PortNumber=12001', 'HTTPPortNumber=8016', 'IPAddressV4=0.0.0.0',
        f'DataBaseDirectory={SERVER}\\data', f'LoggingDirectory={SERVER}\\logs', 'StartupChores=Nightly', 'Language=ENG'])
    return data


def path_places(data):
    """(places, files) that name SERVER in processes: what rewrite_paths changes."""
    import re
    rx = re.compile(re.escape(SERVER.encode()) + rb'(?=[\\/"\'\r]|$)', re.I | re.M)
    hits = {}
    for n in os.listdir(data):
        if n.endswith('.pro'):
            with open(os.path.join(data, n), 'rb') as f:
                k = len(rx.findall(f.read()))
            if k:
                hits[n] = k
    return sum(hits.values()), len(hits)


if __name__ == '__main__':
    print(build(sys.argv[1]))
