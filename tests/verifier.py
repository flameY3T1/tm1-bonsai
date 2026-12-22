"""Drive the verifier instance `velowerk_dev` (see CLAUDE.md, section Verifier instance).

    python3 tests/verifier.py reset   # fresh data from prod-copy, no chores, Admin without password
    python3 tests/verifier.py start
    python3 tests/verifier.py stop
Never points at the productive instance. Paths and port come from environment
variables; the defaults are examples:

    TM1DB_VERIFIER_DIR     Windows path of the verifier's server folder (holds data, logs, tm1s.cfg)
    TM1DB_VERIFIER_PORT    its HTTPPortNumber
    TM1DB_VERIFIER_SOURCE  data folder copied by reset
    TM1DB_TM1S_EXE         Windows path of tm1s.exe
"""
import glob
import json
import os
import shutil
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tm1files import cub  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.environ.get('TM1DB_VERIFIER_SOURCE', os.path.join(ROOT, 'prod-copy', 'velowerk', 'data'))
WIN = os.environ.get('TM1DB_VERIFIER_DIR', r'C:\TM1\velowerk_dev')
# the same folder as this script sees it: under WSL C:\x is /mnt/c/x
WORK = WIN if os.name == 'nt' else '/mnt/' + WIN[0].lower() + WIN[2:].replace('\\', '/')
DATA = os.path.join(WORK, 'data')
EXE = os.environ.get('TM1DB_TM1S_EXE', r'C:\Program Files\ibm\tm1_64\bin64\tm1s.exe')
URL = f"https://localhost:{os.environ.get('TM1DB_VERIFIER_PORT', '8026')}/api/v1/"


def _ps(command):
    return subprocess.run(['powershell.exe', '-NoProfile', '-Command', command], capture_output=True, text=True).stdout.strip()


def stop():
    # the command line identifies our instance; the productive one runs as a service without it
    _ps("Get-CimInstance Win32_Process -Filter \"Name='tm1s.exe'\" | Where-Object { $_.CommandLine -like '*" + os.path.basename(WORK.rstrip('/\\')) + "*' } "
        "| ForEach-Object { Stop-Process -Id $_.ProcessId -Force }")
    time.sleep(2)


def reset():
    if not os.path.isfile(os.path.join(WORK, 'tm1s.cfg')):  # else tm1s.exe hangs in a window 'Data directory not specified'
        raise SystemExit(f'no tm1s.cfg in {WIN}: set TM1DB_VERIFIER_DIR to the verifier server folder')
    stop()
    shutil.rmtree(DATA, ignore_errors=True)
    shutil.copytree(SRC, DATA, copy_function=shutil.copyfile)
    for p in glob.glob(os.path.join(DATA, '*.cho')):
        os.remove(p)
    admin_without_password()


def admin_without_password():
    p = os.path.join(DATA, '}ClientProperties.cub')
    c = cub.read(open(p, 'rb').read())
    admin = dict(c.tables[0])['Admin']
    drop = {i for n, i in c.tables[1] if n in ('PASSWORD', 'PasswordLastTimeUpdated')}
    c.cells = [x for x in c.cells if not (x[0][0] == admin and x[0][1] in drop)]
    st = os.stat(p)
    with open(p, 'wb') as f:
        f.write(cub.write(c))
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))  # a newer .cub than its .feeders makes the server rebuild all feeders


def start(timeout=90):
    stop()
    log = os.path.join(WORK, 'logs', 'tm1server.log')
    # a leftover tm1s.log makes tm1s.exe wait in a dialog window
    for p in glob.glob(os.path.join(WORK, 'logs', 'tm1s.log')) + glob.glob(os.path.join(WORK, 'logs', '*.rej')) + [log]:
        if os.path.exists(p):
            os.remove(p)
    _ps(f"Start-Process -FilePath '{EXE}' -ArgumentList '-z','{WIN}' -WindowStyle Minimized")
    end = time.time() + timeout
    while time.time() < end:
        time.sleep(3)
        if os.path.exists(log) and 'TM1 Server is ready' in open(log, errors='replace').read():
            return [line[40:] for line in open(log, errors='replace') if ' ERROR ' in line or ' FATAL ' in line]
    # rule errors open a dialog window and the server never gets ready
    found = [line[40:].strip() for line in open(log, errors='replace') if ' ERROR ' in line] if os.path.exists(log) else []
    stop()
    raise TimeoutError(f'verifier not ready, errors in {log}: {found[-3:]}')


def rest(path, body=None):
    cmd = ['curl.exe', '-sk', '-u', 'Admin:', '--max-time', '120', URL + path]
    if body is not None:
        cmd += ['-H', 'Content-Type: application/json', '-X', 'POST', '--data-binary', '@-']  # stdin: a long MDX overflows the Windows command line
    return json.loads(subprocess.run(cmd, capture_output=True, input=None if body is None else json.dumps(body).encode()).stdout or b'{}')


def ti(code):
    r = rest('ExecuteProcessWithReturn', {'Process': {'PrologProcedure': code}})
    if r.get('ProcessExecuteStatusCode') != 'CompletedSuccessfully':
        raise RuntimeError(f'TI failed: {r}')


def cells(cube, dimension, member):
    """{tuple of the other dimensions' element names: value} for one member, leaf level, as the server returns it."""
    dims = [d['Name'] for d in rest(f"Cubes('{cube}')/Dimensions?$select=Name")['value']]
    others = [d for d in dims if d != dimension]
    leaves = ['{TM1FILTERBYLEVEL(TM1SUBSETALL([%s]),0)}' % d for d in others]
    mdx = 'SELECT NON EMPTY %s ON 0, NON EMPTY %s ON 1 FROM [%s] WHERE ([%s].[%s])' % (leaves[-1], ' * '.join(leaves[:-1]), cube, dimension, member)
    r = rest('ExecuteMDX?$expand=Axes($expand=Tuples($expand=Members($select=Name))),Cells($select=Ordinal,Value)', {'MDX': mdx})
    if 'error' in r:
        raise LookupError(r['error']['message'])
    cols = [t['Members'][0]['Name'] for t in r['Axes'][0]['Tuples']]
    rows = [tuple(m['Name'] for m in t['Members']) for t in r['Axes'][1]['Tuples']]
    return {(*rows[c['Ordinal'] // len(cols)], cols[c['Ordinal'] % len(cols)]): c['Value'] for c in r['Cells'] if c['Value'] is not None}


if __name__ == '__main__':
    print({'reset': reset, 'start': start, 'stop': stop}[sys.argv[1]]())
