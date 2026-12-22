"""Element names inside the text files of a TM1 data directory: rules (.rux),
processes (.pro) and views (.xbv), plus the element lists of subsets (.sub) and
views (.vue). All are UTF-8 with BOM and CRLF.

A name counts as a reference when it is a whole quoted or bracketed token:
'name', "name" or [name]. TM1 compares names without case and spaces, so does
this module (see key).

shortcut: names built at run time ('MG_' | !Company) and names read from
data sources are invisible here; a renamed or deleted element can still break
such a rule. The verifier instance is the check for that.
"""
import os
import re

EXTENSIONS = ('.rux', '.pro', '.xbv')
# a bracket with quotes inside is a rule area (['a','b']); its names are the quoted ones
TOKEN = re.compile(r"'([^'\r\n]*)'|\"([^\"\r\n]*)\"|\[([^\[\]'\"\r\n]*)\]")
MDX_LENGTH = re.compile(r'^391,(\d+)\r?\n([^\r\n]*)', re.M)
# MDX inside a TI string ('{[Customer].[C_DE_0050]}') names elements in brackets
BRACKET = re.compile(r'\[([^\[\]\r\n]*)\]')
LISTS = ('.sub', '.vue')


def key(name):
    """What TM1 compares of a name: no case, no spaces ('User 1' is 'user1', 'Ärzte' is 'ärzte')."""
    return name.lower().replace(' ', '')


def files(data):
    """Text files of the model, without the server's timestamped backups."""
    for folder, _, names in os.walk(data):
        for n in sorted(names):
            if n.lower().endswith(EXTENSIONS):
                yield os.path.join(folder, n)


def _read(path):
    with open(path, 'rb') as f:
        return f.read().decode('utf-8', 'surrogateescape')


def _names(line):
    """(start, end, name) of every reference in a line: whole quoted or bracketed tokens,
    and bracketed names inside a quoted string."""
    for m in TOKEN.finditer(line):
        g = next(i for i in (1, 2, 3) if m.group(i) is not None)
        yield m.start(g), m.end(g), m.group(g)
        if g != 3:
            for b in BRACKET.finditer(m.group(g)):
                yield m.start(g) + b.start(1), m.start(g) + b.end(1), b.group(1)


def _any_of(keys, limit=2000):
    """A quick test whether a text holds any of the names (as key) anywhere, ignoring case and spaces.
    shortcut: above `limit` names every text passes (one huge pattern costs more than it saves)."""
    if not hasattr(keys, '__iter__') or len(keys) > limit:  # a test by key (model.Gone) has no names to list
        return lambda s: True
    rx = re.compile('|'.join(map(re.escape, sorted(keys, key=len, reverse=True))))
    return lambda s: rx.search(key(s))


def references(data, names):
    """{name: [(file, line number)]} for every name that some text file mentions. names
    may be a test by key (model.Gone): the name is then the token as written."""
    many = not hasattr(names, '__iter__')  # model.Gone: only a test
    wanted = names if many else {key(n): n for n in names}
    found = {}
    if not wanted:
        return found
    some = _any_of(wanted)
    for p in files(data):
        s = _read(p)
        if not some(s):  # a file that holds none of the names anywhere is not split into tokens
            continue
        for no, line in enumerate(s.split('\n'), 1):
            for _, _, token in _names(line):
                n = (token if key(token) in wanted else None) if many else wanted.get(key(token))
                if n is not None:
                    found.setdefault(n, []).append((p, no))
    return found


def rename_in_zips(data, mapping):
    """Replace names as whole words in the XML parts of zip files below data, such as
    uploaded workbooks (`}externals/*.xlsx`): text (`<t>`), string literals in formulas
    (`<f>`) and cached values (`<v>`) that are not numbers. Markup, attributes and numbers
    stay. Returns {file: number of replacements}.

    shortcut: checked by reopening the zip and parsing every changed part, not by
    Excel or the server. Upgrade when a workbook is found that Excel rejects.
    """
    import xml.etree.ElementTree as ET
    import zipfile
    from xml.sax.saxutils import escape

    if not mapping:
        return {}
    wanted = {key(escape(o)): escape(n) for o, n in mapping.items()}
    # spaces between any two letters, as TM1 ignores them
    rx = re.compile(r'(?<![A-Za-z0-9_])(' + '|'.join(' *'.join(map(re.escape, o)) for o in sorted(wanted, key=len, reverse=True)) + r')(?![A-Za-z0-9_])', re.I)
    # only text, never markup: <t> text, string literals in <f> formulas, non-numeric cached <v> values
    node = re.compile(rb'(<(t|f|v)(?:\s[^>]*)?>)([^<]*)(</\2>)')
    # Excel writes plain quotes inside <f>; &quot; is the escaped form some writers use
    literal = re.compile(rb'"[^"]*"|&quot;.*?&quot;')

    def swap(text):
        nonlocal k
        out, n = rx.subn(lambda x: wanted[key(x.group(1))], text.decode('utf-8', 'surrogateescape'))
        k += n
        return out.encode('utf-8', 'surrogateescape')

    def in_node(m):
        tag, body = m.group(2), m.group(3)
        if tag == b't':
            body = swap(body)
        elif tag == b'f':
            body = literal.sub(lambda x: swap(x.group(0)), body)
        elif not re.fullmatch(rb'\s*[-+]?[0-9.eE+-]+\s*', body):  # a number stays a number
            body = swap(body)
        return m.group(1) + body + m.group(4)

    changed = {}
    for folder, _, names in os.walk(data):
        for n in sorted(names):
            p = os.path.join(folder, n)
            if not zipfile.is_zipfile(p):
                continue
            with zipfile.ZipFile(p) as z:
                parts = [(i, z.read(i)) for i in z.infolist()]
            count, out = 0, []
            for info, raw in parts:
                if info.filename.lower().endswith(('.xml', '.rels')):
                    k = 0
                    raw = node.sub(in_node, raw)
                    if k:
                        ET.fromstring(raw)  # a broken part raises before anything is written
                    count += k
                out.append((info, raw))
            if count:
                with zipfile.ZipFile(p + '.tmp', 'w') as z:
                    for info, raw in out:
                        z.writestr(info, raw)
                with zipfile.ZipFile(p + '.tmp') as z:
                    if z.testzip() is not None:
                        raise ValueError(f'rewritten zip is damaged: {p}')
                os.replace(p + '.tmp', p)
                changed[p] = count
    return changed


def rename(data, mapping):
    """Replace quoted and bracketed names. Returns {file: number of replacements}."""
    wanted = {key(old): new for old, new in mapping.items()}
    changed = {}
    if not wanted:
        return changed
    some = _any_of(wanted)
    for p in files(data):
        s = _read(p)
        if not some(s):  # holds none of the names: nothing to replace
            continue
        count, lines = 0, []
        for line in s.split('\n'):
            cut = 0
            for start, end, token in sorted(_names(line)):
                if start >= cut and key(token) in wanted:  # a replaced token hides the ones inside it
                    lines.append(line[cut:start] + wanted[key(token)])
                    cut = end
                    count += 1
            lines.append(line[cut:] + '\n')
        s = ''.join(lines)[:-1]
        if count:
            # a view stores the length of its MDX line in front of it
            # the length counts bytes, not characters (views with umlauts)
            s = MDX_LENGTH.sub(lambda m: f'391,{len(m.group(2).encode("utf-8", "surrogateescape"))}' + m.group(0)[m.end(1) - m.start(0):], s)
            with open(p, 'wb') as f:
                f.write(s.encode('utf-8', 'surrogateescape'))
            changed[p] = count
    return changed


def records(lines, where=''):
    """(line, code, value, body) per record of a view or subset file (`code,value` lines);
    body: the lines that belong to the record (names after 270 and 373, the MDX after a
    non-empty 275 or 391), the layout in follow_lists. A bare number is a column width."""
    i = 0
    while i < len(lines):
        line = lines[i]
        code, _, value = line.partition(',')
        i += 1
        n = int(value) if code in ('270', '373') and value.isdigit() else 1 if code in ('275', '391') and value else 0
        if i + n > len(lines):
            raise ValueError(f'list runs past the end of {where or "the file"}')
        yield line, code, value, lines[i:i + n]
        i += n


def follow_lists(data, dimension, mapping):
    """Follow renamed ({old: new}) and deleted ({old: None}) elements of `dimension` in
    subsets (`<dimension>}subs/*.sub`, `<dimension>}hiers/<hierarchy>}subs/*.sub`) and views (`*.vue`). Returns {file: number of changes}.

    The server drops a name it does not know from a subset without any message and never
    rewrites the file, so a renamed element would silently leave every subset and view.
    Lines that name elements:
        270,<n>         then n lines, one element name each (static subset)
        275,<bytes>     then one line of MDX (dynamic subset), empty after `275,` if static
        7,<dimension>   in a view: starts the subset of one dimension, titles first
        373,<n>         in a view: n lines `<position in the subset>,<name>`, the title elements
    A renamed name is replaced, in MDX as a bracketed name. A deleted name leaves the list;
    a title on it moves to the first name of its list, as the server does.

    shortcut: deleted names stay in MDX and in titles over a named or dynamic subset
    (the residue search reports them).
    mapping may be a model.Gone: all of its names deleted.
    """
    wanted = {key(old): new for old, new in mapping.items()} if hasattr(mapping, '__iter__') else mapping
    changed = {}
    if not wanted:
        return changed
    some = _any_of(wanted)
    for folder, _, names in os.walk(data):
        # subsets of another hierarchy lie in `<dimension>}hiers/<hierarchy>}subs`
        own = os.path.basename(folder).lower() == dimension.lower() + '}subs' or (
            folder.lower().endswith('}subs') and os.path.basename(os.path.dirname(folder)).lower() == dimension.lower() + '}hiers')
        for f in sorted(names):
            if not f.lower().endswith(LISTS) or f.lower().endswith('.sub') and not own:
                continue
            p = os.path.join(folder, f)
            s = _read(p)
            if not some(s):
                continue
            src = s.split('\r\n')
            out, count = [], 0
            ours = f.lower().endswith('.sub')
            subsets = []  # per subset of a view, in file order: [of our dimension, its names if a static list]
            for line, code, value, body in records(src, p):
                if code == '7':
                    ours = key(value) == key(dimension)
                    subsets.append([ours, None])
                elif code == '270' and ours:
                    kept = [wanted.get(key(x), x) for x in body]
                    count += sum(a != b for a, b in zip(kept, body))
                    body = [x for x in kept if x is not None]
                    line = f'270,{len(body)}'
                    if subsets:
                        subsets[-1][1] = body
                elif code == '275' and body:
                    if ours:
                        new = BRACKET.sub(lambda m: '[' + (wanted.get(key(m.group(1))) or m.group(1)) + ']', body[0])
                        count += new != body[0]
                        body = [new]
                    line = f'275,{len(body[0].encode("utf-8", "surrogateescape"))}'
                elif code == '373':
                    titles = []
                    for j, title in enumerate(body):
                        pos, _, name = title.partition(',')
                        mine, block = subsets[j] if j < len(subsets) else (False, None)
                        if mine:
                            new = wanted.get(key(name), name) or (block[0] if block else name)
                            count += new != name
                            name = new
                            lower = [key(x) for x in block or ()]
                            # a subset can hold an element twice: a position that still fits stays
                            if key(name) in lower and not (pos.isdigit() and lower[int(pos) - 1:int(pos)] == [key(name)]):
                                pos = lower.index(key(name)) + 1
                        titles.append(f'{pos},{name}')
                    body = titles
                out.append(line)
                out += body
            if count:
                with open(p, 'wb') as h:
                    h.write('\r\n'.join(out).encode('utf-8', 'surrogateescape'))
                changed[p] = count
    return changed
