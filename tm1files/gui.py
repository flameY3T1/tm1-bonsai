"""Browser front end for a run file. It holds no logic of its own: it shows
`model.summary` and `model.elements`, edits the run file and calls `run.run`;
its second view shows `compare.compare` of two data folders.

    python3 -m tm1files.gui run.json [port]      # then open the printed link

Listens on 127.0.0.1 only: the page can delete and overwrite directories.
Other programs on the machine reach 127.0.0.1 too (under WSL also those on the
Windows side), so every request needs the key from the link printed at start.
"""
import hmac
import json
import os
import re
import secrets
import sys
import threading
import traceback
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import compare, model, run, text

PAGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'gui.html')
FONT = os.path.join(os.path.dirname(PAGE), 'SpaceGrotesk-Bold.woff')  # headings; bold, Latin only, license in SpaceGrotesk-OFL.txt
EMPTY = {'source': '', 'target': '', 'steps': []}
RUNNING = threading.Lock()
PROGRESS = []  # log lines of the current or last run or comparison, polled by the page while it runs
LAST = {}  # the last finished comparison, so a reloaded or new page shows it without comparing again
COMPARING, CANCEL = threading.Event(), threading.Event()  # a comparison runs; Stop was pressed (never touches a run)


def _now():
    """The newest progress line, so a refused request says how far the running work is."""
    return f' Now: {PROGRESS[-1]}' if PROGRESS else ''


class Cancelled(Exception):
    pass


class Handler(BaseHTTPRequestHandler):
    spec_path = None
    port = None
    key = None  # set at start; the link carries it once, then a cookie
    cache = {}

    def _send(self, status, body, kind='application/json'):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _local(self):
        # against DNS rebinding: a foreign page that resolves its name to 127.0.0.1 sends its own Host
        return self.headers.get('Host') in (f'127.0.0.1:{self.port}', f'localhost:{self.port}')

    def _authorized(self):
        c = SimpleCookie(self.headers.get('Cookie', '')).get('tm1key')
        return bool(self.key) and c is not None and hmac.compare_digest(c.value, self.key)

    def _spec(self):
        """The run file with paths made absolute, as run.run needs it."""
        return run.load(self.spec_path) if os.path.exists(self.spec_path) else dict(EMPTY)

    def _raw(self):
        if not os.path.exists(self.spec_path):
            return dict(EMPTY)
        with open(self.spec_path, encoding='utf-8-sig') as f:
            return json.load(f)

    def _source(self):
        src = self._spec()['source']
        if not os.path.isdir(src):
            raise ValueError(f'source is not a directory: {src!r}')
        return src

    def do_GET(self):
        if not self._local():
            return self._send(403, {'error': 'wrong host'})
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path == '/' and self.key and hmac.compare_digest(q.get('key', ''), self.key):
            # the key leaves the address bar and lives on as a cookie that foreign pages cannot send
            self.send_response(303)
            self.send_header('Set-Cookie', f'tm1key={self.key}; HttpOnly; SameSite=Strict; Path=/')
            self.send_header('Location', '/')
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        if not self._authorized():
            return self._send(403, {'error': 'open the link that the server printed at start'})
        try:
            if url.path == '/':
                with open(PAGE, 'rb') as f:
                    return self._send(200, f.read(), 'text/html; charset=utf-8')
            if url.path == '/' + os.path.basename(FONT):
                with open(FONT, 'rb') as f:
                    return self._send(200, f.read(), 'font/woff')
            if url.path == '/api/spec':
                return self._send(200, {'path': self.spec_path, 'spec': self._raw()})
            if url.path == '/api/summary':
                # of=target: the result of the last run, to show before and after
                src = self._spec()['target'] if q.get('of') == 'target' else self._source()
                if not os.path.isdir(src):
                    raise ValueError(f'not a directory yet: {src!r}')
                if q.get('fresh') or src not in self.cache:
                    if not RUNNING.acquire(blocking=False):
                        return self._send(409, {'error': 'A run or comparison is in progress, read the model when it is done.' + _now()})
                    try:
                        PROGRESS.clear()
                        self.cache[src] = model.summary(src, log=PROGRESS.append)
                    finally:
                        RUNNING.release()
                return self._send(200, self.cache[src])
            if url.path == '/api/elements':
                return self._send(200, model.elements(self._source(), q['dimension']))
            if url.path == '/api/children':
                return self._send(200, model.children(self._source(), q['dimension'], q.get('name'), q.get('hierarchy')))
            if url.path == '/api/hierarchies':
                return self._send(200, model.hierarchies(self._source(), q['dimension']))
            if url.path == '/api/years':
                return self._send(200, model.time_dimensions(self._source()))
            if url.path == '/api/admins':
                return self._send(200, model.admins(self._source()))
            if url.path == '/api/attributes':
                return self._send(200, model.attributes(self._source(), q['dimension']))
            if url.path == '/api/check':
                # what run.run would refuse or warn about, before anything is copied
                spec = self._spec()
                try:
                    run.check(spec)
                    general = None
                except ValueError as e:
                    general = str(e)
                found = model.cubes_without_dimension(spec['source']) if os.path.isdir(spec.get('source', '')) else {}
                return self._send(200, {'general': general, 'steps': run.lint(spec, found), 'broken': run.broken_cubes(spec, found)})
            if url.path == '/api/compare/last':
                return self._send(200, LAST)
            if url.path == '/api/progress':
                return self._send(200, {'log': list(PROGRESS), 'running': RUNNING.locked(), 'comparing': COMPARING.is_set()})
            return self._send(404, {'error': 'not found'})
        except Exception as e:
            return self._fail(e)

    def do_POST(self):
        # a JSON body forces a CORS preflight on foreign pages, which this server never answers
        if not self._local() or self.headers.get('Content-Type') != 'application/json':
            return self._send(403, {'error': 'wrong host or content type'})
        if not self._authorized():
            return self._send(403, {'error': 'open the link that the server printed at start'})
        url = urlparse(self.path)
        try:
            body = json.loads(self.rfile.read(int(self.headers.get('Content-Length', 0))) or b'{}')
            if url.path == '/api/spec':
                with open(self.spec_path, 'w', encoding='utf-8') as f:
                    json.dump(body, f, indent=1, ensure_ascii=False)
                    f.write('\n')
                return self._send(200, {'saved': self.spec_path})
            if url.path == '/api/preview':
                # what a delete_elements step would hit: names, and where text files mention them
                src = self._source()
                leaves = body.get('leaves', True)
                names = run.matching(src, body['dimension'], body['match'], leaves) if body.get('match') else body.get('names', [])
                if body.get('keep'):  # a keep_elements step deletes the others
                    stay = model.kept(src, body['dimension'], names)
                    names = [n for n, _, _ in model.elements(src, body['dimension']) if n not in stay]
                refs = text.references(src, names)
                return self._send(200, {'names': names, 'mentioned': {n: [f'{os.path.relpath(p, src)}:{no}' for p, no in h[:3]] for n, h in refs.items()}})
            if url.path == '/api/cancel':
                if COMPARING.is_set():
                    CANCEL.set()  # the comparison raises at its next progress line, at most a second or two later
                return self._send(200, {'cancelling': COMPARING.is_set()})
            if url.path == '/api/compare':
                if not body.get('a', '').strip() or not body.get('b', '').strip():
                    raise ValueError('Enter both folders, version A and version B.')
                base = os.path.dirname(self.spec_path)
                a, b = (os.path.normpath(os.path.join(base, body[k].strip())) for k in ('a', 'b'))
                for p in (a, b):
                    if not os.path.isdir(p):
                        raise ValueError(f'not a directory: {p!r}')
                if not RUNNING.acquire(blocking=False):
                    return self._send(409, {'error': 'A run or comparison is already in progress.' + _now()})
                def log(line):
                    if CANCEL.is_set():
                        raise Cancelled()
                    PROGRESS.append(line)
                try:
                    PROGRESS.clear()
                    CANCEL.clear()
                    COMPARING.set()
                    try:
                        r = compare.compare(a, b, log=log)
                        LAST.clear()  # only now: a stopped comparison keeps the one before
                        LAST.update(r)
                        return self._send(200, r)
                    except Cancelled:
                        return self._send(200, {'cancelled': True})
                finally:
                    COMPARING.clear()
                    RUNNING.release()
            if url.path == '/api/run':
                # two tabs would build in the same <target>.partial
                if not RUNNING.acquire(blocking=False):
                    return self._send(409, {'error': 'A run is already in progress.' + _now()})
                try:
                    PROGRESS.clear()
                    dst = run.run(self._spec(), replace=bool(body.get('replace')), log=PROGRESS.append)
                finally:
                    RUNNING.release()
                self.cache.pop(dst, None)
                return self._send(200, {'log': list(PROGRESS)})
            return self._send(404, {'error': 'not found'})
        except Exception as e:
            return self._fail(e)

    def _fail(self, e):
        known = isinstance(e, (ValueError, KeyError, re.error, OSError, json.JSONDecodeError))
        if not known:
            traceback.print_exc()
        return self._send(400 if known else 500, {'error': f'{type(e).__name__}: {e}'})

    def log_message(self, *args):
        pass


def main():
    if len(sys.argv) not in (2, 3):
        sys.exit(__doc__)
    Handler.spec_path = os.path.abspath(sys.argv[1])
    Handler.port = int(sys.argv[2]) if len(sys.argv) == 3 else 8765
    Handler.key = secrets.token_urlsafe(24)
    server = ThreadingHTTPServer(('127.0.0.1', Handler.port), Handler)
    print(f'http://127.0.0.1:{Handler.port}/?key={Handler.key}  run file {Handler.spec_path}', flush=True)
    server.serve_forever()


if __name__ == '__main__':
    main()
