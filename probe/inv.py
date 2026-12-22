
import struct, sys, os, glob, collections
D = sys.argv[1]
def parse_dim(p):
    b = open(p,'rb').read(); o = 0
    magic, n = struct.unpack_from('<HI', b, 0); o = 6
    a, c = struct.unpack_from('<HH', b, o); o += 4
    o += 8  # two int32
    els = []
    for i in range(n):
        (l,) = struct.unpack_from('<H', b, o); o += 2
        name = b[o:o+l]; o += l
        o += 12
        t = chr(b[o]); o += 1
        kids = []
        if t == 'c':
            while True:
                (k,) = struct.unpack_from('<i', b, o); o += 4
                if k == -1: break
                (w,) = struct.unpack_from('<d', b, o); o += 8
                kids.append((k, w))
        els.append((name, t, kids))
    return magic, els, o, len(b)
def parse_cub_head(p):
    b = open(p,'rb').read(4096); o = 2; dims = []
    while True:
        (l,) = struct.unpack_from('<I', b, o)
        if l == 0 or l > 256: break
        name = b[o+4:o+4+l].decode('latin1'); o += 4 + l
        (cnt,) = struct.unpack_from('<I', b, o); o += 4
        dims.append((name, cnt))
    return dims
print("== DIMS (name, total, n, c, s, parsed_ok)")
dimstat = {}
for p in sorted(glob.glob(os.path.join(D, '*.dim'))):
    nm = os.path.basename(p)[:-4]
    try:
        m, els, o, L = parse_dim(p)
        c = collections.Counter(t for _, t, _ in els)
        dimstat[nm] = (len(els), dict(c), o, L)
        if not nm.startswith('}'):
            nonascii = sum(1 for e in els if any(x > 127 for x in e[0]))
            print(f"{nm:34} {len(els):6} {dict(c)} end={o}/{L} nonascii={nonascii}")
    except Exception as e:
        print(f"{nm:34} FAIL {e!r}")
ctl = [k for k in dimstat if k.startswith('}')]
print("control dims parsed:", len(ctl), "failed/other see above")
print("== CUBES (size, dims x counts)")
for p in sorted(glob.glob(os.path.join(D, '*.cub')), key=os.path.getsize, reverse=True):
    nm = os.path.basename(p)[:-4]
    if nm.startswith('}ElementAttributes') or nm.startswith('}Stats'): continue
    try:
        d = parse_cub_head(p)
        print(f"{os.path.getsize(p):9} {nm:28} " + ' x '.join(f"{a}[{c}]" for a, c in d))
    except Exception as e:
        print(nm, 'FAIL', repr(e))
