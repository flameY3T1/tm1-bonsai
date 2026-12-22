"""Self-check for the run file, the command line and the GUI server, on the test model
of tests/fixture.py in a temporary directory.

    prlimit --as=2000000000 python3 tests/gui_check.py
"""
import json
import os
import subprocess
import shutil
import socket
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from tm1files import compare, cub, dim, gui, model, run, text  # noqa: E402
import fixture  # noqa: E402


def call(port, path, body=None, headers=None):
    h = {'Host': f'127.0.0.1:{port}', 'Cookie': 'tm1key=test-key', **({'Content-Type': 'application/json'} if body is not None else {}), **(headers or {})}
    req = urllib.request.Request(f'http://127.0.0.1:{port}{path}', None if body is None else json.dumps(body).encode(), h)
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def free_ports(n):
    """n ports nothing listens on now: fixed ones may belong to a server running on this machine."""
    socks = [socket.socket() for _ in range(n)]
    for so in socks:
        so.bind(('127.0.0.1', 0))
    ports = [so.getsockname()[1] for so in socks]
    for so in socks:
        so.close()
    return ports


if __name__ == '__main__':  # spawned workers (Windows) import this script again
    cfg_port, cfg_http, chain_port, chain_http = free_ports(4)
    with tempfile.TemporaryDirectory() as tmp:
        src = fixture.build(os.path.join(tmp, 'demo'))
        spec_path = os.path.join(tmp, 'run.json')
        spec = {'source': os.path.relpath(src, tmp), 'target': 'out/data', 'steps': [
            {'step': 'delete_elements', 'dimension': 'Customer', 'match': 'C_AT_.*'},
            {'step': 'delete_cells', 'cube': 'Sales', 'where': {'Period': ['Y2024']}},
            {'step': 'delete_cells', 'cube': 'Terms'}]}

        # the command line refuses foreign and nested targets
        for bad, why in (({**spec, 'target': os.path.join(src, 'x')}, 'contain'), ({**spec, 'steps': [{'step': 'rmtree'}]}, 'unknown step')):
            json.dump(bad, open(spec_path, 'w'))
            r = subprocess.run([sys.executable, '-m', 'tm1files', spec_path], cwd=ROOT, capture_output=True, text=True)
            assert r.returncode == 1 and why in r.stderr, r.stderr
        os.makedirs(os.path.join(tmp, 'foreign'))
        open(os.path.join(tmp, 'foreign', 'keep.txt'), 'w').close()  # an empty folder may be used as target
        json.dump({**spec, 'target': 'foreign'}, open(spec_path, 'w'))
        r = subprocess.run([sys.executable, '-m', 'tm1files', spec_path, '--replace'], cwd=ROOT, capture_output=True, text=True)
        assert r.returncode == 1 and 'not made by a run' in r.stderr and os.path.isdir(os.path.join(tmp, 'foreign')), r.stderr
        # a refused step leaves no half-done target behind (accounts 1200, 1800 ... are in rules);
        # the rename first makes lint leave Account to the run, so the step fails in the run
        json.dump({**spec, 'steps': spec['steps'] + [{'step': 'rename_elements', 'dimension': 'Account', 'mapping': {'0100': '0199'}},
                                                     {'step': 'delete_elements', 'dimension': 'Account', 'match': '1.*'}]}, open(spec_path, 'w'))
        r = subprocess.run([sys.executable, '-m', 'tm1files', spec_path], cwd=ROOT, capture_output=True, text=True)
        assert r.returncode == 1 and 'mentioned in text files' in r.stderr and not os.path.exists(os.path.join(tmp, 'out', 'data')), r.stderr
        # steps that cannot work are refused before anything is copied
        bad = [{'step': 'delete_cells', 'cube': 'Sales', 'where': {'Version': ['FC1']}},
               {'step': 'delete_cube', 'cube': 'zz_scratch'}, {'step': 'randomize_cube', 'cube': 'zz_scratch', 'seed': 'a'},
               {'step': 'randomize_cube', 'cube': 'Price', 'seed': 'a', 'spread': 2},
               {'step': 'delete_elements', 'dimenson': 'Account', 'names': ['1800']},
               {'step': 'anonymize_attribute', 'dimension': 'Staff', 'attribute': 'no_such_attribute', 'pattern': 'x'},
               {'step': 'rename_elements', 'dimension': 'Customer', 'mapping': {'C_DE_0001': 'X'}},
               {'step': 'delete_elements', 'dimension': 'Customer', 'names': ['C_DE_0001']}]
        found = run.lint({'source': src, 'steps': bad})
        assert [(i, k) for i, k, _ in found] == [(1, 'error'), (3, 'error'), (4, 'error'), (5, 'error'), (6, 'error'), (8, 'warning')], found
        assert not run.lint({**run.load(os.path.join(ROOT, 'examples', 'demo.json')), 'source': src})
        with open(os.path.join(tmp, 'bom.json'), 'w', encoding='utf-8-sig') as f:  # as PowerShell 5.1 writes it
            json.dump({'source': src, 'target': os.path.join(tmp, 'bom_dev'), 'steps': []}, f)
        assert run.load(os.path.join(tmp, 'bom.json'))['steps'] == []
        assert not run.lint({'source': src, 'steps': [{'step': 'delete_clients', 'keep': ['admin']}]}), 'keep ignores case, as the step does'
        # a spread that is no number, and keep_elements with a name only hierarchy KAM has
        found = run.lint({'source': src, 'steps': [{'step': 'randomize_cube', 'cube': 'Price', 'seed': 'a', 'spread': '0.3'},
                                                   {'step': 'keep_elements', 'dimension': 'Customer', 'names': ['KAM_03']}]})
        assert [(i, k) for i, k, _ in found] == [(1, 'error'), (2, 'error')], found
        # what renaming refuses in the run: a name in a rule that another dimension also has, a pattern without {n}
        found = run.lint({'source': src, 'steps': [{'step': 'rename_elements', 'dimension': 'Currency', 'mapping': {'EUR': 'EURO'}},
                                                   {'step': 'anonymize_elements', 'dimension': 'Customer', 'match': 'C_AT_.*', 'pattern': 'CUSTOMER'}]})
        assert [(i, k) for i, k, _ in found] == [(1, 'error'), (2, 'error')] and 'ReportCurrency' in found[0][2] and '{n}' in found[1][2], found
        # a pattern after a rename of its dimension: lint cannot check it, the run says when it matches nothing
        lines = []
        run.run({'source': src, 'target': os.path.join(tmp, 'matchless', 'data'), 'steps': [
            {'step': 'anonymize_elements', 'dimension': 'Customer', 'match': 'C_AT_.*', 'pattern': 'CUSTOMER_{n}'},
            {'step': 'delete_elements', 'dimension': 'Customer', 'match': 'C_AT_.*'}]}, log=lines.append)
        assert 'warning: step 2: pattern C_AT_.* matches nothing in Customer at this point' in lines, lines
        # what the step would refuse in the run, and with force the rules that stop the server, before the copy
        for force, kind, why in ((False, 'error', 'set force'), (True, 'warning', run.RULE_AREAS)):
            found = run.lint({'source': src, 'steps': [{'step': 'delete_elements', 'dimension': 'Account', 'names': ['1800'], 'force': force}]})
            assert [(i, k) for i, k, _ in found] == [(1, kind)] and why in found[0][2] and 'Finance.RUX' in found[0][2], found
        # '1200' only in the formula of 1800, '4000' in a DB(): the cells those statements calculate change
        found = run.lint({'source': src, 'steps': [{'step': 'delete_elements', 'dimension': 'Account', 'names': ['1200', '4000'], 'force': True}]})
        assert len(found) == 1 and run.RULES_NAME in found[0][2] and 'Finance.RUX (1200), Finance.RUX (4000)' in found[0][2], found
        # a set in an area that also names a kept year: the whole statement goes, so it counts as a formula; a string compared with @< is no element
        rux = os.path.join(tmp, 'Sets.RUX')
        open(rux, 'w').write("['2024'] = N: 1;\n['Year':{'2024','2026'}] = N: 2;\n['Year':{'2024','2025'}] = N: 3;\n['X'] = S: IF(DB('C', '1') @< '2025', 'a', 'b');\n")
        got = run._rules({'2024': [(rux, 1), (rux, 2), (rux, 3)], '2025': [(rux, 3), (rux, 4)]})
        assert got == (['Sets.RUX (2024)', 'Sets.RUX (2025)'], ['Sets.RUX (2024)']), got
        # what an earlier step removes counts no more: Finance's rule and view, a private view of a deleted user
        own = fixture.build(os.path.join(tmp, 'lint'))
        open(os.path.join(own, 'anna.berg', 'Finance}vues', 'Mine.xbv'), 'w').write("['C_DE_0003']\n")
        one = {'step': 'delete_elements', 'dimension': 'Customer', 'names': ['C_DE_0003']}
        assert [k for _, k, _ in run.lint({'source': own, 'steps': [one]})] == ['error']
        assert not run.lint({'source': own, 'steps': [{'step': 'delete_clients'}, one]})
        assert not run.lint({'source': own, 'steps': [{'step': 'delete_cube', 'cube': 'Finance'},
                                                      {'step': 'delete_elements', 'dimension': 'Account', 'names': ['1800']}]})
        # a server backup in a folder of the data folder: neither checked nor copied
        bak = os.path.join(own, 'TM1Backup_2021')
        os.makedirs(bak)
        shutil.copy(os.path.join(own, 'Customer.dim'), bak)
        open(os.path.join(bak, 'Old.pro'), 'w').write("x = 'C_DE_0004';\n")
        assert not run.lint({'source': own, 'steps': [{'step': 'delete_elements', 'dimension': 'Customer', 'names': ['C_DE_0004']}]})
        lines = []
        run.run({'source': own, 'target': os.path.join(tmp, 'no_backup', 'data')}, log=lines.append)
        assert not os.path.exists(os.path.join(tmp, 'no_backup', 'data', 'TM1Backup_2021')) and os.path.isdir(os.path.join(tmp, 'no_backup', 'data', 'anna.berg')), lines
        assert 'not copied, copies of a model that the server does not load: TM1Backup_2021' in lines, lines
        assert 'TM1Backup' not in json.dumps(compare.compare(own, os.path.join(tmp, 'no_backup', 'data'))), 'the comparison skips it too'
        json.dump({**spec, 'steps': bad[:1]}, open(spec_path, 'w'))
        r = subprocess.run([sys.executable, '-m', 'tm1files', spec_path], cwd=ROOT, capture_output=True, text=True)
        assert r.returncode == 1 and 'nothing copied' in r.stderr and "not in Version: ['FC1']" in r.stderr and not os.path.exists(os.path.join(tmp, 'out', 'data.partial')), r.stderr

        # tm1s.cfg: refused when it would start the copy as the source
        cfg = {'ServerName': 'demo_dev', 'PortNumber': cfg_port, 'HTTPPortNumber': cfg_http, 'AuditLogOn': 'F',
               'DataBaseDirectory': r'C:\TM1\demo_dev\data', 'LoggingDirectory': r'C:\TM1\demo_dev\logs'}
        for bad, why in (({k: v for k, v in cfg.items() if k != 'LoggingDirectory'}, 'must set LoggingDirectory'),
                         ({**cfg, 'PortNumber': '12001'}, 'as in the source'),
                         ({**cfg, 'DataBaseDirectory': fixture.SERVER + '\\data\\'}, 'as in the source'),
                         ({**cfg, 'LoggingDirectory': fixture.SERVER.lower() + '\\logs'}, 'as in the source'),
                         ({**cfg, 'DataBaseDirectory': r'C:\TM1\demo_dev\..\demo/data'}, 'as in the source'),
                         ({**cfg, 'LoggingDirectory': fixture.SERVER + '\\data'}, 'as in the source'),
                         ({**cfg, 'LoggingDirectory': fixture.SERVER + '\\data\\newlogs'}, 'inside the source'),
                         ({**cfg, 'LoggingDirectory': os.path.join(src, 'newlogs')}, 'inside the source'),
                         ({**cfg, 'PortNumber': 8016, 'HTTPPortNumber': 12001}, 'as in the source'),
                         ({**cfg, 'PortNumber': 12999, 'HTTPPortNumber': '12999'}, 'two different'),
                         ({**cfg, 'PortNumber': 'x'}, 'two different'),
                         ({**cfg, 'startupchores': 'Nightly'}, 'StartupChores')):
            try:
                run.check({**spec, 'source': src, 'target': os.path.join(tmp, 'out', 'data'), 'cfg': bad})
                raise AssertionError(why)
            except ValueError as e:
                assert why in str(e), e
        try:
            run.check({**spec, 'source': src, 'target': os.path.join(os.path.dirname(src), 'data_dev'), 'cfg': cfg})
            raise AssertionError('shared tm1s.cfg must be refused')
        except ValueError as e:
            assert 'share' in str(e), e
        assert not run.lint({'source': src, 'cfg': {**cfg, 'StartupChores': None}})
        found = run.lint({'source': src, 'cfg': {**cfg, 'LoggingDirectory': 'logs'}})
        assert [k for _, k, _ in found] == ['warning'] and 'not compared' in found[0][2], found
        raw = b'# PortNumber=1\r\nServerName=a\r\nLanguage = ENG\r\nx=1\r\nLANGUAGE=DEU\r\nStartupChores=t\r\n'
        assert run.configure(raw, {'language': 'GER', 'StartupChores': None, 'New': 'T'}) == \
            b'# PortNumber=1\r\nServerName=a\r\nlanguage=GER\r\nx=1\r\nNew=T\r\n'
        os.makedirs(os.path.join(tmp, 'server', 'data'))
        open(os.path.join(tmp, 'server', 'tm1s.cfg'), 'w').write('ServerName=other\n')
        try:
            run.run({**spec, 'source': src, 'target': os.path.join(tmp, 'server', 'data'), 'cfg': cfg}, log=lambda _: None)
            raise AssertionError('foreign tm1s.cfg must be refused')
        except ValueError as e:
            assert 'not made by a run' in str(e) and open(os.path.join(tmp, 'server', 'tm1s.cfg')).read() == 'ServerName=other\n', e
        # a bare data folder: no tm1s.cfg beside it, no }Groups.dim, no }Clients.dim
        bare = os.path.join(tmp, 'bare', 'data')
        shutil.copytree(src, bare)
        os.remove(os.path.join(bare, '}Groups.dim'))
        os.remove(os.path.join(bare, '}Clients.dim'))
        plain = {'source': bare, 'steps': [{'step': 'delete_clients'}]}
        assert [k for _, k, _ in run.lint(plain)] == ['error'], 'cubes over }Clients without }Clients.dim'
        for f in os.listdir(bare):
            if f.endswith('.cub') and '}Clients' in {d for d, _ in cub.read_dims(os.path.join(bare, f))}:
                os.remove(os.path.join(bare, f))
        plain = {'source': bare, 'target': os.path.join(tmp, 'bare_dev', 'data'), 'cfg': cfg, 'steps': [{'step': 'delete_clients'}]}
        assert [k for _, k, _ in run.lint(plain)] == ['warning'], run.lint(plain)
        try:
            run.check({**plain, 'rewrite_paths': True})
            raise AssertionError('rewrite_paths without the source tm1s.cfg must be refused')
        except ValueError as e:
            assert 'needs the source' in str(e), e
        assert model.admins(src) == ['Admin'], model.admins(src)
        run.check(plain)
        run.run(plain, log=lambda _: None)
        assert open(os.path.join(tmp, 'bare_dev', 'tm1s.cfg'), 'rb').read().startswith(b'[TM1S]\r\nServerName=demo_dev\r\n')
        assert [e.name for e in dim.load(os.path.join(tmp, 'bare_dev', 'data', '}Groups.dim')).elements] == fixture.GROUPS
        # paths in processes: the source folder as a whole path part, any case; demo_dev stays
        os.makedirs(os.path.join(tmp, 'pro'))
        pro = os.path.join(tmp, 'pro', 'p.pro')
        open(pro, 'wb').write(b'586,"C:\\TM1\\demo\\import\\a.csv"\r\ns = \'c:\\tm1\\DEMO\';\r\nx="C:\\TM1\\demo_dev\\y"\r\n')
        # and in text cells of cubes; other folders and shares in one pass, a subfolder before its parent
        c = cub.read(open(os.path.join(src, '}ElementAttributes_Staff.cub'), 'rb').read())
        t = [i for i, (_, v) in enumerate(c.cells) if isinstance(v, str)]
        c.cells[t[0]] = (c.cells[t[0]][0], r'\\fs1\TM1\prod\x.csv')
        c.cells[t[1]] = (c.cells[t[1]][0], r'd:\tm1data\Prod\Sub\y;D:\TM1Data\prod\z')
        open(os.path.join(tmp, 'pro', 'k.cub'), 'wb').write(cub.write(c))
        folders = {r'C:\TM1\demo': r'D:\dev\v', r'\\fs1\tm1\prod': r'\\fs1\tm1\dev',
                   r'D:\TM1Data\prod': r'D:\TM1Data\dev', r'D:\TM1Data\prod\sub': r'E:\s'}
        assert run.rewrite_paths(os.path.join(tmp, 'pro'), folders) == {'p': 2, 'k.cub': 3}
        assert run.ODBC.search(b'560,"x"\r\n562,"ODBC"\r\n') and run.ODBC.search(b"ODBCOpen('dsn', 'u', 'p');")
        assert not [p for p in os.listdir(src) if p.endswith('.pro') and run.ODBC.search(open(os.path.join(src, p), 'rb').read())], 'the test model has no ODBC'
        assert run._path_rx(r'C:\TM1\v').search(b'sDir=C:\\TM1\\v\r\nx=1'), 'a path at the end of a CRLF line'
        assert open(pro, 'rb').read() == b'586,"D:\\dev\\v\\import\\a.csv"\r\ns = \'D:\\dev\\v\';\r\nx="C:\\TM1\\demo_dev\\y"\r\n', open(pro, 'rb').read()
        got = [v for _, v in cub.read(open(os.path.join(tmp, 'pro', 'k.cub'), 'rb').read()).cells if isinstance(v, str)]
        assert got[:2] == [r'\\fs1\tm1\dev\x.csv', r'E:\s\y;D:\TM1Data\dev\z'] and got[2:] == [v for _, v in c.cells if isinstance(v, str)][2:], got[:3]
        for bad in ({'import': r'D:\x'}, {r'D:\x': r'd:\X\\'}, [r'D:\x']):
            try:
                run.check({**spec, 'source': src, 'target': os.path.join(tmp, 'out', 'data'), 'paths': bad})
                raise AssertionError(f'paths {bad} must be refused')
            except ValueError as e:
                assert 'absolute Windows folders' in str(e), e
        try:
            run.check({**spec, 'source': src, 'target': os.path.join(tmp, 'out', 'data'), 'rewrite_paths': True})
            raise AssertionError('rewrite_paths without cfg must be refused')
        except ValueError as e:
            assert 'needs cfg' in str(e), e
        # MDX inside TI strings is searched, and a view's MDX length survives lengths such as 39
        os.makedirs(os.path.join(tmp, 'txt'))
        open(os.path.join(tmp, 'txt', 'p.pro'), 'wb').write(b"SubsetCreateByMDX('s','{[Customer].[C_DE_0050]}');\r\n")
        open(os.path.join(tmp, 'txt', 'v.xbv'), 'wb').write(b'391,39\r\n{[Customer].[C_DE_0050]} + {[D].[abcdefg]}\r\n')
        open(os.path.join(tmp, 'txt', 'u.xbv'), 'wb').write('391,36\r\n{[Customer].[C_DE_0050]} + {[D].[ä]}\r\n'.encode())
        assert len(text.references(os.path.join(tmp, 'txt'), ['C_DE_0050'])['C_DE_0050']) == 3
        text.rename(os.path.join(tmp, 'txt'), {'C_DE_0050': 'CUST_01'})
        assert open(os.path.join(tmp, 'txt', 'p.pro'), 'rb').read() == b"SubsetCreateByMDX('s','{[Customer].[CUST_01]}');\r\n"
        assert open(os.path.join(tmp, 'txt', 'v.xbv'), 'rb').read() == b'391,40\r\n{[Customer].[CUST_01]} + {[D].[abcdefg]}\r\n'
        assert open(os.path.join(tmp, 'txt', 'u.xbv'), 'rb').read() == '391,35\r\n{[Customer].[CUST_01]} + {[D].[ä]}\r\n'.encode(), 'MDX length counts bytes'
        # names inside uploaded workbooks: formulas, cached values, text; special characters escaped
        import zipfile
        os.makedirs(os.path.join(tmp, 'wb'))
        book = os.path.join(tmp, 'wb', 'b.xlsx')
        with zipfile.ZipFile(book, 'w', zipfile.ZIP_DEFLATED) as z:
            z.writestr('xl/sharedStrings.xml', '<sst><si><t>C_DE_0001, C_DE_00011, A&amp;B</t></si></sst>')
            z.writestr('xl/worksheets/sheet1.xml', '<row r="1800"><c r="A1"><f>DBRW(A1,&quot;1800&quot;)*1800</f><v>1800</v></c>'
                       '<c t="str"><f>X()</f><v>C_DE_0001</v></c><c><f>DBRW($B$1,"C_DE_0001")</f></c></row>')
            z.writestr('xl/media/x.bin', b'C_DE_0001')
        assert text.rename_in_zips(os.path.join(tmp, 'wb'), {'C_DE_0001': 'CUST_01', 'A&B': 'C<D', '1800': 'ACCOUNT_1'}) == {book: 5}
        with zipfile.ZipFile(book) as z:
            assert z.testzip() is None and z.read('xl/media/x.bin') == b'C_DE_0001'
            assert z.read('xl/sharedStrings.xml') == b'<sst><si><t>CUST_01, C_DE_00011, C&lt;D</t></si></sst>', z.read('xl/sharedStrings.xml')
            # markup and numbers stay, the string literal in the formula changes
            assert z.read('xl/worksheets/sheet1.xml') == (b'<row r="1800"><c r="A1"><f>DBRW(A1,&quot;ACCOUNT_1&quot;)*1800</f><v>1800</v></c>'
                                                         b'<c t="str"><f>X()</f><v>CUST_01</v></c><c><f>DBRW($B$1,"CUST_01")</f></c></row>'), z.read('xl/worksheets/sheet1.xml')
        spec['cfg'] = cfg

        # GUI: save the run file through the page, then run it twice
        gui.Handler.spec_path, gui.Handler.port, gui.Handler.key = spec_path, 0, 'test-key'
        server = ThreadingHTTPServer(('127.0.0.1', 0), gui.Handler)
        port = gui.Handler.port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        assert call(port, '/')[0] == 200
        assert call(port, '/api/spec', headers={'Host': 'evil.example:80'})[0] == 403
        # without the key from the start link: refused; the link sets the cookie
        assert call(port, '/api/spec', headers={'Cookie': ''})[0] == 403
        assert call(port, '/api/run', {}, {'Cookie': 'tm1key=wrong'})[0] == 403
        r = urllib.request.Request(f'http://127.0.0.1:{port}/?key=test-key', headers={'Host': f'127.0.0.1:{port}'})
        try:
            urllib.request.build_opener(type('NoRedirect', (urllib.request.HTTPRedirectHandler,), {'redirect_request': lambda *a: None})).open(r)
            raise AssertionError('start link must redirect')
        except urllib.error.HTTPError as e:
            assert e.code == 303 and 'tm1key=test-key' in e.headers['Set-Cookie'] and 'SameSite=Strict' in e.headers['Set-Cookie'], e.headers
        assert call(port, '/api/run', {}, {'Content-Type': 'text/plain'})[0] == 403
        # Stop: a comparison ends at its next progress line, the page gets {'cancelled': True}, the lock is free again
        real, got = gui.compare.compare, []

        def slow(a, b, log):
            while True:
                log('cube 1 of 1')
                threading.Event().wait(0.05)
        gui.compare.compare = slow
        t = threading.Thread(target=lambda: got.append(call(port, '/api/compare', {'a': '.', 'b': '.'})))
        t.start()
        while not json.loads(call(port, '/api/progress')[1])['comparing']:
            threading.Event().wait(0.05)
        assert json.loads(call(port, '/api/cancel', {})[1]) == {'cancelling': True}
        t.join(10)
        gui.compare.compare = real
        assert got and got[0][0] == 200 and json.loads(got[0][1]) == {'cancelled': True}, got
        p = json.loads(call(port, '/api/progress')[1])
        assert not p['running'] and not p['comparing'], p
        # the last finished comparison stays on the server for a new page; a stopped one does not replace it
        assert json.loads(call(port, '/api/compare/last')[1]) == {}
        st, body = call(port, '/api/compare', {'a': os.path.relpath(src, tmp), 'b': os.path.relpath(src, tmp)})
        assert st == 200 and json.loads(call(port, '/api/compare/last')[1]) == json.loads(body), st
        bad = urllib.request.Request(f'http://127.0.0.1:{port}/api/run', b'{', {'Host': f'127.0.0.1:{port}', 'Content-Type': 'application/json', 'Cookie': 'tm1key=test-key'})
        try:
            urllib.request.urlopen(bad)
            raise AssertionError('a broken body must be refused')
        except urllib.error.HTTPError as e:
            assert e.code == 400 and b'JSONDecodeError' in e.read()
        assert call(port, '/api/spec', spec)[0] == 200 and json.load(open(spec_path)) == spec
        status, body = call(port, '/api/summary')
        summary = json.loads(body)
        assert status == 200 and sum(c['cells'] for c in summary['cubes']) > 10_000, status
        status, body = call(port, '/api/preview', {'dimension': 'Customer', 'match': 'C_AT_.*'})
        names = json.loads(body)['names']
        assert status == 200 and names and all(n.startswith('C_AT_') for n in names)
        status, body = call(port, '/api/elements?dimension=no_such_dimension')
        assert status == 400 and b'FileNotFoundError' in body
        status, body = call(port, '/api/run', {})
        assert status == 200, body
        assert call(port, '/api/run', {})[0] == 400  # target exists, no replace
        status, body = call(port, '/api/run', {'replace': True})
        assert status == 200, body
        assert f'residues: 0 of {len(names)} '.encode() in body, body
        server.shutdown()

        out = os.path.join(tmp, 'out', 'data')
        # a refused step on a repeated run keeps the last good copy
        good = sorted(os.listdir(out))
        json.dump({**spec, 'steps': spec['steps'] + [{'step': 'delete_elements', 'dimension': 'Account', 'match': '1.*'}]}, open(spec_path, 'w'))
        r = subprocess.run([sys.executable, '-m', 'tm1files', spec_path, '--replace'], cwd=ROOT, capture_output=True, text=True)
        assert r.returncode == 1 and sorted(os.listdir(out)) == good and not os.path.exists(out + '.partial'), r.stderr
        lines = []
        after = {c['name']: c['cells'] for c in model.summary(out, log=lines.append)['cubes']}
        assert lines[0].startswith('cube 1 of ') and lines[-1] == 'dimensions', lines[:2]
        before = {c['name']: c['cells'] for c in summary['cubes']}
        assert after['Terms'] == 0 and before['Terms'] > 0
        c = cub.read(open(os.path.join(out, 'Sales.cub'), 'rb').read())
        j = [d for d, _ in c.dims].index('Period')
        periods = {n for n, i in c.tables[j] if i in {co[j] for co, _ in c.cells}}
        assert periods and not any(p.startswith('2024-') for p in periods), sorted(periods)[:5]
        assert not set(names) & {n for n, _, _ in model.elements(out, 'Customer')}
        found = model.residues(src, [n.lower() for n in names])
        assert set(found) == {n.lower() for n in names}  # found where they are, any case
        # every cube whose element table holds them, also where the byte after a name is a letter or digit
        holding = {f for f in os.listdir(src) if f.endswith('.cub') and set(names) <= {n for t in cub.read(open(os.path.join(src, f), 'rb').read()).tables for n, _ in t}}
        assert len(holding) == 4 and all(holding <= set(fs) for fs in found.values()), (holding, found[names[0].lower()])
        assert not any(model.BACKUP.search(f) for _, _, fs in os.walk(out) for f in fs)
        assert not os.path.exists(os.path.join(out, 'Sales.feeders'))  # they held the deleted customers
        # changed files keep the source's time, so the server keeps stored feeders
        assert all(os.stat(os.path.join(out, f)).st_mtime_ns == os.stat(os.path.join(src, f)).st_mtime_ns for f in ('Sales.cub', 'Customer.dim'))
        # a run that neither renames nor deletes elements keeps them
        lines, run._Meter.EVERY = [], 0  # every piece read reports, as a long one does every few seconds
        run.run({'source': src, 'target': os.path.join(tmp, 'kept', 'data'), 'steps': [{'step': 'randomize_cube', 'cube': 'Sales', 'seed': 's'}]}, log=lines.append)
        run._Meter.EVERY = 3
        assert os.path.isfile(os.path.join(tmp, 'kept', 'data', 'Sales.feeders'))
        assert any(l.startswith('progress: copying the source: ') for l in lines) and any(l.startswith('progress: Sales.cub: ') for l in lines) and cub.progress is None, lines
        assert model.remaining(time.monotonic() - 10, 25, 100) == ', about 30 s left' and model.remaining(time.monotonic() - 1, 25, 100) == '', 'estimate'
        # renaming in a dimension of a cube with stored feeders: they keep the old names, the run drops them all
        lines = []
        run.run({'source': src, 'target': os.path.join(tmp, 'renamed', 'data'), 'steps': [
            {'step': 'rename_elements', 'dimension': 'Customer', 'mapping': {'C_DE_0001': 'RENAMED_1'}}]}, log=lines.append)
        assert not os.path.exists(os.path.join(tmp, 'renamed', 'data', 'Sales.feeders')) and any('stored feeders removed: Sales' in x for x in lines), lines
        assert os.path.exists(os.path.join(out, run.MARKER)) and not os.path.exists(out + '.old')  # swapped by renaming
        # a forced delete of an account that a rule names: the server would skip that rule statement, the log says so
        lines = []
        run.run({'source': src, 'target': os.path.join(tmp, 'forced', 'data'), 'steps': [
            {'step': 'delete_elements', 'dimension': 'Account', 'names': ['1800'], 'force': True},
            {'step': 'delete_elements', 'dimension': 'Customer', 'names': ['C_DE_0001'], 'force': True}]}, log=lines.append)
        warned = [x for x in lines if 'the server skips those statements' in x]
        assert len(warned) == 1 and 'step 1' in warned[0] and 'Finance.RUX (1800)' in warned[0], lines
        # keep one year: what is named after it, leaves named after no year; found by time_dimensions
        assert [(t['dimension'], t['years']) for t in model.time_dimensions(src)] == [('Period', {'2024': 13, '2025': 13})], model.time_dimensions(src)
        assert run.lint({'source': src, 'steps': [{'step': 'keep_elements', 'dimension': 'Period', 'year': 2023}]})[0][1] == 'error'
        # a dimension whose leaves are mostly not periods takes no year: numbers there may read as year and month
        os.makedirs(os.path.join(tmp, 'nums'))
        shutil.copytree(src, os.path.join(tmp, 'nums', 'data'))
        nums = fixture.Dimension('Station')
        for e in ('190405', '202401', '202501', 'S_1', 'S_2', 'S_3', 'S_4'):
            nums.add(e)
        fixture._put_dim(os.path.join(tmp, 'nums', 'data'), nums)
        found = run.lint({'source': os.path.join(tmp, 'nums', 'data'), 'steps': [{'step': 'keep_elements', 'dimension': 'Station', 'year': 2024}]})
        assert [k for _, k, _ in found] == ['error'] and 'no time dimension' in found[0][2] and 'Station' not in str(model.time_dimensions(os.path.join(tmp, 'nums', 'data'))), found
        # month 00 is the year's own element; a year nothing is named after keeps nothing, not only the undated leaves
        ys = fixture.Dimension('Years')
        for e in ('2024', '202400', '202401', '2025', '202500', '202501', 'Other'):
            ys.add(e)
        fixture._put_dim(os.path.join(tmp, 'nums', 'data'), ys)
        assert model.year_names(os.path.join(tmp, 'nums', 'data'), 'Years', 2024) == ['2024', '202400', '202401', 'Other']
        found = run.lint({'source': os.path.join(tmp, 'nums', 'data'), 'steps': [{'step': 'keep_elements', 'dimension': 'Years', 'year': 2026}]})
        assert [k for _, k, _ in found] == ['error'] and 'named after the year 2026' in found[0][2], found
        # a cube whose dimension the source lacks: a warning for the source, none once a step deletes the cube, which the run can do
        # (the attribute cube of a dimension deleted by hand), with the rest of that dimension
        nd = os.path.join(tmp, 'nums', 'data')
        ga = fixture.Dimension('}ElementAttributes_Ghost').add('Name', 'g')
        fixture._put_dim(nd, ga)
        fixture._put_cube(nd, ga.name, [('Ghost', ['g1']), (ga.name, ['Name'])], {('g1', 'Name'): 'old name'})
        os.makedirs(os.path.join(nd, 'Ghost}subs'))
        fixture._text(os.path.join(nd, 'Ghost}subs', 'All.sub'), ['g1'])
        fixture._text(os.path.join(nd, 'Rebuild.pro'), ["DimensionCreate('Ghost');"])  # a mention keeps no rest of a dimension already gone
        with open(os.path.join(nd, 'Unreadable.cub'), 'wb') as f:  # a cube no step names does not stop the check
            f.write(b'\x99\x99')
        found = run.lint({'source': nd, 'steps': []})
        os.remove(os.path.join(nd, 'Unreadable.cub'))
        assert [(i, k) for i, k, _ in found] == [(0, 'warning')] and '"cube": "}ElementAttributes_Ghost"' in found[0][2], found
        drop = {'source': nd, 'target': os.path.join(tmp, 'nums', 'out'), 'steps': [{'step': 'delete_cube', 'cube': ga.name}]}
        assert not run.lint(drop) and not run.broken_cubes(drop, model.cubes_without_dimension(nd)), run.lint(drop)
        run.run(drop, log=lambda _: None)
        assert not [n for n in os.listdir(os.path.join(tmp, 'nums', 'out')) if 'Ghost' in n], os.listdir(os.path.join(tmp, 'nums', 'out'))
        assert run.lint({'source': nd, 'steps': [{'step': 'delete_cube', 'cube': '}ElementAttributes_Customer'}]})[-1][1] == 'error', 'a sound control cube stays'
        try:
            run.check({'source': src, 'target': os.path.join(tmp, 'y', 'data'), 'steps': [{'step': 'keep_elements', 'dimension': 'Period', 'year': 2025, 'names': ['Y2025']}]})
            raise AssertionError('year and names together')
        except ValueError as e:
            assert 'year only works' in str(e), e
        run.run({'source': src, 'target': os.path.join(tmp, 'year', 'data'), 'steps': [
            {'step': 'keep_elements', 'dimension': 'Period', 'year': 2025, 'force': True}]}, log=lambda _: None)
        assert [n for n, _, _ in model.elements(os.path.join(tmp, 'year', 'data'), 'Period')] == ['Y2025'] + fixture.PERIODS[12:]
        # a deleted name that another dimension still has as element is no residue: counted apart
        lines = []
        run.run({'source': src, 'target': os.path.join(tmp, 'twice', 'data'), 'steps': [
            {'step': 'delete_elements', 'dimension': 'ReportCurrency', 'names': ['EUR'], 'force': True}]}, log=lines.append)
        assert any(x.startswith('1 removed names are still elements of other dimensions') and 'Currency 1' in x for x in lines), lines
        assert 'residues: 0 of 1' in '\n'.join(lines), lines
        assert not any('rule' in x for x in lines), lines  # Finance's ['EUR', …] is Currency's EUR: Finance has no ReportCurrency
        # dim_only: only the .dim changes, the cubes stay; the server drops their cells, residues there are not counted
        lines, target = [], os.path.join(tmp, 'dimonly', 'data')
        run.run({'source': src, 'target': target, 'steps': [
            {'step': 'keep_elements', 'dimension': 'Product', 'names': ['L_CITY'], 'force': True, 'dim_only': True}]}, log=lines.append)
        assert all(open(os.path.join(src, c + '.cub'), 'rb').read() == open(os.path.join(target, c + '.cub'), 'rb').read() for c in ('Price', 'Sales')), 'cubes untouched'
        assert 'P_MTB_1' not in {n for n, _, _ in model.elements(target, 'Product')}
        assert any(x.startswith('3 cubes keep the cells') for x in lines) and 'residues: 0 of' in '\n'.join(lines), lines
        # the swap tries again when Windows holds the fresh folder for a moment
        real, tries = os.rename, []
        os.rename = lambda a, b: tries.append(a) or (real(a, b) if len(tries) > 2 else (_ for _ in ()).throw(PermissionError(a)))
        try:
            run._rename(os.path.join(tmp, 'forced'), os.path.join(tmp, 'forced2'))
        finally:
            os.rename = real
        assert len(tries) == 3 and os.path.isdir(os.path.join(tmp, 'forced2')), tries
        # log settings beside the target: a file no run wrote stays over repeated runs, one a run wrote follows the source
        quiet, read = (lambda _: None), (lambda p: open(p).read())
        src_log = os.path.join(os.path.dirname(src), 'tm1s-log.properties')
        open(src_log, 'w').write('source 1\n')
        mine = {'source': src, 'target': os.path.join(tmp, 'mine', 'data'), 'cfg': cfg}
        os.makedirs(os.path.join(tmp, 'mine'))
        open(os.path.join(tmp, 'mine', 'tm1s-log.properties'), 'w').write('mine\n')
        for replace in (False, True, True):
            run.run(mine, replace, quiet)
            assert read(os.path.join(tmp, 'mine', 'tm1s-log.properties')) == 'mine\n', 'a log file that no run wrote was replaced'
        ours = {'source': src, 'target': os.path.join(tmp, 'ours', 'data'), 'cfg': cfg}
        t, t_log, t_cfg = ours['target'], os.path.join(tmp, 'ours', 'tm1s-log.properties'), os.path.join(tmp, 'ours', 'tm1s.cfg')
        run.run(ours, log=quiet)
        run.run({k: v for k, v in ours.items() if k != 'cfg'}, True, quiet)  # a run without cfg in between does not forget whose it is
        open(src_log, 'w').write('source 2\n')
        run.run(ours, True, quiet)
        assert read(t_log) == 'source 2\n', read(t_log)
        # a server still answering on a port of the target: refused before anything is copied
        with socket.socket() as so:
            so.bind(('127.0.0.1', 0)); so.listen()
            busy = {**ours, 'cfg': {**cfg, 'HTTPPortNumber': so.getsockname()[1]}}
            try:
                run.run(busy, True, quiet)
                raise AssertionError('a target with a listening server was replaced')
            except ValueError as e:
                assert 'stop it before replacing' in str(e) and not os.path.exists(t + '.partial'), e
        # a run from a run's target: the source's marker does not come along, so a log file beside the new target that no run wrote stays
        chain = {'source': t, 'target': os.path.join(tmp, 'chain', 'data'), 'cfg': {
            'ServerName': 'chain_dev', 'PortNumber': chain_port, 'HTTPPortNumber': chain_http,
            'DataBaseDirectory': r'C:\TM1\chain_dev\data', 'LoggingDirectory': os.path.join(tmp, 'chain', 'logs')}}
        os.makedirs(os.path.join(tmp, 'chain'))
        open(os.path.join(tmp, 'chain', 'tm1s-log.properties'), 'w').write('custom\n')
        for replace in (False, True):
            run.run(chain, replace, quiet)
            assert read(os.path.join(tmp, 'chain', 'tm1s-log.properties')) == 'custom\n', replace
        assert os.path.isdir(os.path.join(tmp, 'chain', 'logs')), 'LoggingDirectory not created'
        # the same with other case (a Windows drive under WSL ignores it, normcase does not know)
        os.makedirs(os.path.join(tmp, 'case', 'X', 'Data.partial'))
        try:
            run.check({'source': os.path.join(tmp, 'case', 'X', 'Data.partial'), 'target': os.path.join(tmp, 'case', 'x', 'data')})
            raise AssertionError('a source at the target\'s work folder in other case was not refused')
        except ValueError as e:
            assert 'contain each other' in str(e), e
        # a source at the target's work or backup folder, or inside one, carries a run's marker: refused before anything changes
        def tree(d):
            return {os.path.relpath(os.path.join(f, n), d): open(os.path.join(f, n), 'rb').read() for f, _, ns in os.walk(d) for n in ns}
        for i, (s, dst) in enumerate([('x/data.partial', 'x/data'), ('x/data.old', 'x/data'), ('x/data.partial/in', 'x/data')]):
            s, dst = os.path.join(tmp, f'clash{i}', s), os.path.join(tmp, f'clash{i}', dst)
            shutil.copytree(t, s)
            kept = tree(s)
            for replace in (False, True):
                try:
                    run.run({'source': s, 'target': dst}, replace, quiet)
                    raise AssertionError(f'a run from {s} to {dst} was not refused')
                except ValueError as e:
                    assert 'contain each other' in str(e), e
                assert tree(s) == kept and not os.path.exists(dst), (s, replace)
        # a swap that fails at the data folder, tm1s.cfg or the log settings leaves all three as they were; then a retry works
        open(src_log, 'w').write('source 3\n')
        open(os.path.join(t, 'last-good'), 'w').write('x')
        good_cfg = read(t_cfg)
        other = {**ours, 'cfg': {**cfg, 'ServerName': 'other_dev'}}
        for name, fails, times in (('rename', t, 1), ('replace', t_cfg, 1), ('replace', t_log, 1), ('rename', t, 2)):
            real, lines = getattr(os, name), []

            def failing(a, b, real=real, fails=fails, left=[times]):
                if b == fails and left[0]:
                    left[0] -= 1
                    raise IsADirectoryError(b)  # not a PermissionError, which the swap tries again
                return real(a, b)
            setattr(os, name, failing)
            try:
                run.run(other, True, lines.append)
                raise AssertionError(f'{name} to {fails} must fail')
            except IsADirectoryError:
                pass
            finally:
                setattr(os, name, real)
            # twice: the undo fails too, the last good copy stays in .old and the next run puts it back
            assert os.path.exists(os.path.join(t + ('.old' if times == 2 else ''), 'last-good')) and read(t_cfg) == good_cfg and read(t_log) == 'source 2\n', (name, fails)
            assert sorted(os.listdir(os.path.join(tmp, 'ours'))) == ['data.old' if times == 2 else 'data', 'tm1s-log.properties', 'tm1s.cfg'], os.listdir(os.path.join(tmp, 'ours'))
            assert (times == 2) == any('the last good copy stays in' in x and t + '.old' in x for x in lines), lines
        run.run(other, True, quiet)
        assert sorted(os.listdir(os.path.join(tmp, 'ours'))) == ['data', 'tm1s-log.properties', 'tm1s.cfg'], os.listdir(os.path.join(tmp, 'ours'))
        assert not os.path.exists(os.path.join(t, 'last-good')) and 'other_dev' in read(t_cfg) and read(t_log) == 'source 3\n'
        # a target of an older version does not say whose the files beside it are: tm1s.cfg is refused, the log settings stay
        open(os.path.join(t, run.MARKER), 'w').write('made from somewhere\n')
        try:
            run.run(other, True, quiet)
            raise AssertionError('a tm1s.cfg that no run wrote was replaced')
        except ValueError as e:
            assert 'not made by a run' in str(e), e
        open(os.path.join(t, run.MARKER), 'ab').write(run.CFG_OURS)
        open(src_log, 'w').write('source 4\n')
        run.run(other, True, quiet)
        assert read(t_log) == 'source 3\n', read(t_log)
        os.remove(src_log)
        # nothing outside the target is written: the source's server folder reached through a link, a foreign
        # tm1s.cfg.partial, a log folder that is not beside the target
        prod = os.path.dirname(fixture.build(os.path.join(tmp, 'prod')))
        everything = lambda d: (tree(d), sorted(os.path.join(f, x) for f, ds, _ in os.walk(d) for x in ds))
        try:
            os.symlink(prod, os.path.join(tmp, 'alias'), target_is_directory=True)
        except OSError:  # Windows without the right to make links
            pass
        else:
            linked = {'source': os.path.join(prod, 'data'), 'target': os.path.join(tmp, 'alias', 'dev')}
            run.run(linked, log=quiet)
            kept = everything(prod)
            for replace in (False, True):
                try:
                    run.run({**linked, 'cfg': cfg}, replace, quiet)
                    raise AssertionError('the tm1s.cfg of the source was shared')
                except ValueError as e:
                    assert 'share' in str(e), e
            assert everything(prod) == kept, 'the source changed'
            shutil.rmtree(os.path.join(prod, 'dev'))
        kept = everything(prod)
        side = os.path.join(tmp, 'side')
        os.makedirs(side)
        open(os.path.join(side, 'tm1s.cfg.partial'), 'w').write('foreign\n')
        away = {'source': os.path.join(prod, 'data'), 'target': os.path.join(side, 'data'), 'cfg': {**cfg, 'LoggingDirectory': os.path.join(prod, 'newlogs')}}
        for replace in (False, True):  # again with its own tm1s.cfg
            run.run(away, replace, quiet)
            assert sorted(os.listdir(side)) == ['data', 'tm1s.cfg', 'tm1s.cfg.partial'] and read(os.path.join(side, 'tm1s.cfg.partial')) == 'foreign\n', os.listdir(side)
        assert everything(prod) == kept, 'the source changed'
        # a target made without cfg, then a tm1s.cfg of somebody else beside it
        lone = {'source': os.path.join(prod, 'data'), 'target': os.path.join(tmp, 'lone', 'data')}
        run.run(lone, log=quiet)
        open(os.path.join(tmp, 'lone', 'tm1s.cfg'), 'w').write('ServerName=other\n')
        kept = everything(os.path.join(tmp, 'lone'))
        try:
            run.run({**lone, 'cfg': cfg}, True, quiet)
            raise AssertionError('a foreign tm1s.cfg was replaced')
        except ValueError as e:
            assert 'not made by a run' in str(e) and everything(os.path.join(tmp, 'lone')) == kept, e
        try:
            cub.write(cub.Cube('x', [('a', 1), ('b', 1)], [1, 2], [[], [('e', 1)]], []))
            raise AssertionError('an empty element table before a filled one must be refused')
        except ValueError:
            pass
        c = cub.Cube('c', [('a', 1), ('b', 0)], [1, 2], [[('e', 1)], []], [])  # trailing empty tables are not stored
        assert cub.read(cub.write(c)).tables == [[('e', 1)], []]
        from tm1files import dim
        d = dim.Dim('X', [dim.Element('A', 'n'), dim.Element('T', 'c', [(0, 1.0)])], 0, [(102, ['Old', 'A']), (103, ['true'])])
        r = dim.read(dim.write(d))  # second .dim layout with records
        assert r.records == d.records and dim.write(r) == dim.write(d) and [e.name for e in r.elements] == ['A', 'T']
        assert run.WINDOWS_ABSOLUTE.match('C:\\TM1\\x') and run.WINDOWS_ABSOLUTE.match('\\\\srv\\tm1') and not run.WINDOWS_ABSOLUTE.match('.\\data')
        chores = [n for n in os.listdir(out) if n.endswith('.cho')]
        assert chores and not any(b'533,1' in open(os.path.join(out, n), 'rb').read().splitlines() for n in chores)
        src_cfg, new_cfg = (open(os.path.join(d, 'tm1s.cfg'), 'rb').read() for d in (os.path.dirname(src), os.path.dirname(out)))
        got = run.cfg_values(new_cfg)
        assert all(got[k.lower()] == str(v) for k, v in cfg.items()) and 'startupchores' not in got, got
        assert {k: v for k, v in got.items() if k not in {c.lower() for c in cfg}} == \
            {k: v for k, v in run.cfg_values(src_cfg).items() if k not in {c.lower() for c in cfg} | {'startupchores'}}
        # anonymize staff and users on the result; no old name may remain anywhere
        staff = run.matching(out, 'Staff', 'ST_.*')
        users = [n for n, _, _ in model.elements(out, '}Clients') if n != 'Admin']

        def staff_names():
            c = cub.read(open(os.path.join(out, '}ElementAttributes_Staff.cub'), 'rb').read())
            el, at = ({i: n for n, i in t} for t in c.tables)
            return {v for co, v in c.cells if at[co[1]] == 'Name' and el[co[0]].startswith('ST_')}
        real = staff_names()
        mixed = model._numbering(staff, 'ST_{n:04d}', 'x')
        assert mixed == model._numbering(staff, 'ST_{n:04d}', 'x') != model._numbering(staff, 'ST_{n:04d}', 'y')  # repeatable per seed
        assert sorted(mixed.values()) == sorted(model._numbering(staff, 'ST_{n:04d}', None).values()) and mixed[staff[0]] != 'ST_0001'
        model.anonymize_elements(out, 'Staff', staff, 'ST_{n:04d}', {'Name': 'Staff {n}'}, seed='x')
        assert [n for n, _, _ in model.elements(out, 'Staff') if n.startswith('ST_')][0] == mixed[staff[0]]
        # delete all users but Admin: groups, properties, performance monitor and private folder go with them;
        # the comment author is a value, it stays and the residue search names it
        assert os.path.isdir(os.path.join(out, users[0]))
        model.delete_clients(out, keep=['AD min'])  # names ignore case and spaces
        assert [n for d in ('}Clients', '}PerfClients') for n, _, _ in model.elements(out, d)] == ['Admin'] * 2
        assert not os.path.exists(os.path.join(out, users[0]))
        left = model.residues(out, staff + users)
        assert left == {u: ['SalesComment.cub'] for u in users}, left
        try:
            model.delete_clients(out, keep=['nobody'])
            raise AssertionError('a keep that leaves no user must be refused')
        except ValueError:
            pass
        left = staff_names()
        assert real and not real & left, sorted(real & left)[:5]  # 'Anna Berg 0' and the like are gone
        # a person in charge: equal values stay equal, no old value remains anywhere
        c = cub.read(open(os.path.join(out, '}ElementAttributes_CostCenter.cub'), 'rb').read())
        at = {i: n for n, i in c.tables[1]}
        people = [v for co, v in c.cells if at[co[1]] == 'Manager']
        # text cells only, no element table holds them: the search must parse the cells
        assert '}ElementAttributes_CostCenter.cub' in model.residues(out, people[:1]).get(people[0], []), model.residues(out, people[:1])
        # names beyond ASCII ignore case too, in text cells and other files; a name that is no UTF-8 does not break the search
        with tempfile.TemporaryDirectory() as t:
            first = next(i for i, (co, _) in enumerate(c.cells) if at[co[1]] == 'Manager')
            c.cells[first] = (c.cells[first][0], 'ÄRZTIN ÖZDEMIR')
            open(os.path.join(t, '}ElementAttributes_CostCenter.cub'), 'wb').write(cub.write(c))
            open(os.path.join(t, 'x.pro'), 'wb').write("'ÄrztinÖZDEMIR'\n".encode() + b"M\xfcller\nIF(x @= 'User 1');\n")
            found = model.residues(t, ['ärztin özdemir', 'M\udcfcller', 'user1'])
            assert {k: sorted(v) for k, v in found.items()} == {'ärztin özdemir': sorted(['x.pro', '}ElementAttributes_CostCenter.cub']), 'M\udcfcller': ['x.pro'], 'user1': ['x.pro']}, found
            # TM1 ignores case and spaces: 'User 1' in a process is the user USER1
            assert list(text.references(t, ['USER1'])) == ['USER1']
            assert text.rename(t, {'USER1': 'Admin'}) and b"@= 'Admin'" in open(os.path.join(t, 'x.pro'), 'rb').read()
        model.anonymize_attribute(out, 'CostCenter', 'Manager', 'Person {n}')
        c = cub.read(open(os.path.join(out, '}ElementAttributes_CostCenter.cub'), 'rb').read())
        pseudo = [v for co, v in c.cells if at[co[1]] == 'Manager']
        assert len(pseudo) == len(people) and all(v.startswith('Person ') for v in pseudo)
        assert len(set(pseudo)) == len(set(people)) and len(set(zip(people, pseudo))) == len(set(people))
        assert model.residues(out, people) == {}, model.residues(out, people)
        try:
            model.anonymize_elements(out, 'Staff', run.matching(out, 'Staff', 'ST_.*'), 'ST_X')
            raise AssertionError('a pattern without {n} must raise')
        except ValueError:
            pass
        try:
            model.delete_cells(out, 'Sales', {'Period': ['no_such_element']})
            raise AssertionError('unknown element must raise')
        except KeyError:
            pass
        print(f'ok: run via GUI twice, {len(names)} customers deleted, '
              f'{before["Sales"] - after["Sales"]} cells of Sales and {before["Terms"]} of Terms gone, '
              f'{sum(before.values())} -> {sum(after.values())} cells')
