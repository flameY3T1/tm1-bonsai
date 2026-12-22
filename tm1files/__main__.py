"""python3 -m tm1files run.json [--replace] [--check] [--strict]
python3 -m tm1files summary <data directory>

--check only checks the run file against the source, nothing is copied.
--strict ends with exit code 2 when the run or the check logged a warning or found
residues. Errors end with exit code 1. summary prints cubes and dimensions as JSON."""
import json
import re
import sys

from . import model, run

FLAGS = ('--replace', '--check', '--strict')
args = [a for a in sys.argv[1:] if a not in FLAGS]
if len(args) == 2 and args[0] == 'summary':
    json.dump(model.summary(args[1]), sys.stdout, indent=1, ensure_ascii=False)
    sys.exit()
if len(args) != 1 or any(a.startswith('--') and a not in FLAGS for a in sys.argv[1:]):
    sys.exit(__doc__)
warned = []


def log(line):
    print(line, flush=True)
    m = re.match(r'residues: (\d+) of', line)
    if line.startswith('warning:') or (m and m.group(1) != '0'):
        warned.append(line)


try:
    spec = run.load(args[0])
    if '--check' in sys.argv:
        run.check(spec)
        found = run.lint(spec)
        for i, kind, t in found:
            log(f'{kind}: {run.where(i)}: {t}')
        if any(kind == 'error' for _, kind, _ in found):
            sys.exit(1)
        if not found:
            print('ok: no errors, no warnings')
    else:
        run.run(spec, replace='--replace' in sys.argv, log=log)
except (ValueError, KeyError) as e:
    sys.exit(f'error: {e}')
if warned and '--strict' in sys.argv:
    print(f'strict: {len(warned)} warnings', file=sys.stderr)
    sys.exit(2)
