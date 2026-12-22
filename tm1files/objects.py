"""TM1's text objects as a consultant names them: what a file of the data folder is (rule,
process, chore, view, subset) and what changed between two versions of it, in its own terms.
Used by the comparison; reads lines only, writes nothing."""
import difflib
import os

from . import text

DIFF_LINES = 400  # lines of a diff kept per file or section
NAMES = 50  # element names listed per list of a view or subset and kind

KINDS = {'.rux': 'rule', '.pro': 'process', '.cho': 'chore', '.vue': 'view', '.xbv': 'view', '.sub': 'subset'}
SECTIONS = {'572': 'Prolog', '573': 'Metadata', '574': 'Data', '575': 'Epilog'}
CHORE = {'530': 'Start', '531': 'Interval (days, hours, minutes, seconds)', '533': 'Active', '537': 'Execution mode'}


def diff(la, lb):
    return list(difflib.unified_diff(la, lb, 'A', 'B', n=2, lineterm=''))[2:]


def kind_of(rel):
    """{'kind', 'name', 'owner', and for views 'cube', for subsets 'dimension'} of a file in the
    data folder. owner: the user of a private view or subset, else None."""
    parts = rel.replace('\\', '/').split('/')
    base, ext = os.path.splitext(parts[-1])
    kind = KINDS.get(ext.lower(), 'other')
    out = {'kind': kind, 'name': rel if kind == 'other' else base, 'owner': None}
    if kind in ('view', 'subset') and len(parts) >= 2:
        obj = parts[-2].rsplit('}', 1)[0]
        rest = parts[:-2]
        if kind == 'subset' and rest and rest[-1].lower().endswith('}hiers'):  # <dim>}hiers/<hierarchy>}subs
            obj = rest[-1].rsplit('}', 1)[0] + ':' + obj
            rest = rest[:-1]
        out['cube' if kind == 'view' else 'dimension'] = obj
        out['owner'] = rest[-1] if rest else None
    return out


def lists(lines, dimension=None):
    """The subsets of a view or subset file: ([{'dimension', 'elements', 'mdx'}], titles), titles
    in the order of the subsets. A subset file names no dimension: dimension stands for it."""
    blocks, titles = [], []
    for _, code, value, body in text.records(lines):
        if code == '7':
            blocks.append({'dimension': value, 'elements': None, 'mdx': None})
        elif code == '391' and body:  # .xbv: the MDX of the view
            blocks.append({'dimension': None, 'elements': None, 'mdx': body[0]})
        elif code == '270' and value.isdigit() or code == '275' and body:
            if not blocks:
                blocks.append({'dimension': dimension, 'elements': None, 'mdx': None})
            if code == '270':
                blocks[-1]['elements'] = body
            else:
                blocks[-1]['mdx'] = body[0]
        elif code == '373':
            titles = [t.partition(',')[2] for t in body]
    return blocks, titles


def _process(la, lb, dimension):
    def sections(lines):
        out, i = {'Settings': []}, 0
        while i < len(lines):
            code, _, value = lines[i].partition(',')
            i += 1
            if code in SECTIONS and value.isdigit():
                out[SECTIONS[code]] = lines[i:i + int(value)]
                i += int(value)
            else:
                out['Settings'].append(lines[i - 1])
        return out
    sa, sb = sections(la), sections(lb)
    parts = [{'section': n, 'diff': diff(sa.get(n, []), sb.get(n, []))[:DIFF_LINES]}
             for n in ('Prolog', 'Metadata', 'Data', 'Epilog', 'Settings') if sa.get(n, []) != sb.get(n, [])]
    return {'summary': [p['section'] for p in parts], 'detail': {'sections': parts}}


def _chore(la, lb, dimension):
    def fields(lines):
        f, procs = {}, []
        for line in lines:
            code, _, value = line.partition(',')
            if code == '6':
                procs.append(value.strip('"'))
            elif code in CHORE:
                f.setdefault(code, {'1': 'yes', '0': 'no'}.get(value, value) if code == '533' else value)
        return f, procs
    (fa, pa), (fb, pb) = fields(la), fields(lb)
    rows = [[CHORE[c], fa.get(c), fb.get(c)] for c in CHORE if fa.get(c) != fb.get(c)]
    if pa != pb:
        rows.append(['Processes', ', '.join(pa), ', '.join(pb)])
    return {'summary': [f'{n}: {x} → {y}' for n, x, y in rows] or ['other settings'], 'detail': {'fields': rows}}


def _lists(la, lb, dimension):
    try:
        (ba, ta), (bb, tb) = lists(la, dimension), lists(lb, dimension)
    except ValueError:  # a list runs past the end of the file: shown as lines only
        return {'summary': ['not readable as lists'], 'detail': {'lists': []}}
    title_a = {x['dimension']: t for x, t in zip(ba, ta)}
    title_b = {x['dimension']: t for x, t in zip(bb, tb)}
    by_b, in_a = {x['dimension']: x for x in bb}, {x['dimension'] for x in ba}
    rows, summary = [], []
    for x in ba + [y for y in bb if y['dimension'] not in in_a]:
        d, y = x['dimension'], by_b.get(x['dimension'], {'elements': None, 'mdx': None})
        ea, eb = x['elements'] or [], y['elements'] or []
        sa, sb = set(ea), set(eb)
        gone, came = [e for e in ea if e not in sb], [e for e in eb if e not in sa]
        mdx = [x['mdx'], y['mdx']] if x['mdx'] != y['mdx'] else None
        title = [title_a.get(d), title_b.get(d)] if title_a.get(d) != title_b.get(d) else None
        if gone or came or mdx or title:
            rows.append({'dimension': d, 'gone': gone[:NAMES], 'came': came[:NAMES], 'gone_n': len(gone), 'came_n': len(came), 'mdx': mdx, 'title': title})
            what = [f'{len(gone)} elements out' if gone else '', f'{len(came)} elements in' if came else '',
                    'MDX' if mdx else '', f'title {title[0]} → {title[1]}' if title else '']
            summary.append((f'{d}: ' if d else '') + ', '.join(w for w in what if w))
    return {'summary': summary or ['layout or settings'], 'detail': {'lists': rows}}


DESCRIBE = {'process': _process, 'chore': _chore, 'view': _lists, 'subset': _lists}


def describe(kind, la, lb, dimension=None):
    """What changed, in the terms of the object: {'summary': [text], 'detail': {...}}; the
    detail's keys depend on the kind (sections, fields, lists), rules and other files have none."""
    f = DESCRIBE.get(kind)
    return f(la, lb, dimension) if f else {'summary': [], 'detail': {}}
