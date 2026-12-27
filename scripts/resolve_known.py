#!/usr/bin/env python3
"""One batched Commons API call resolving known-good video titles -> transcode URLs."""
import json, urllib.request, urllib.parse, hashlib, os, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UA = {'User-Agent': 'rtsp-vision-pipeline-dev/0.1 (source farm builder)'}
TITLES = [
    'File:Traffic.ogv',
    'File:Elite Factory in Nazareth Illit video 4.ogv',
    'File:Elite Factory in Nazareth Illit video 5.ogv',
    'File:Kregel Windmill Factory Museum Turret Lathe 2.webm',
    'File:Walking in BRISTOL - UK - 4K 60fps (UHD).webm',
    'File:Fox Point State Park - Wilmington, DE - Dji Mini 2 drone video.webm',
    'File:4-Cars of Central Link Light Rail.webm',
    'File:Miami International Airport (MIA) June 2024 VID (0).webm',
]

def api(params):
    url = 'https://commons.wikimedia.org/w/api.php?' + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)

def md5_hash(fn):
    return hashlib.md5(fn.encode('utf-8')).hexdigest()

def head_size(url):
    try:
        req = urllib.request.Request(url, headers=UA, method='HEAD')
        with urllib.request.urlopen(req, timeout=20) as r:
            return int(r.headers.get('content-length', '0'))
    except Exception:
        return -1

d = api({'action': 'query', 'format': 'json', 'titles': '|'.join(TITLES),
         'prop': 'imageinfo', 'iiprop': 'url|size|mime'})
pages = d.get('query', {}).get('pages', {})
found = []
for p in pages.values():
    title = p.get('title', '')
    if 'missing' in p or not title:
        print('missing:', title); continue
    ii = (p.get('imageinfo') or [{}])[0]
    w, h = ii.get('width') or 0, ii.get('height') or 0
    fn = title.replace('File:', '').replace(' ', '_')
    h32 = md5_hash(fn)
    base = 'https://upload.wikimedia.org/wikipedia/commons/transcoded/%s/%s/%s' % (h32[0], h32[:2], urllib.parse.quote(fn))
    hit = None
    for tq in ('720p.vp9.webm', '480p.vp9.webm'):
        tu = '%s/%s' % (base, urllib.parse.quote(fn + '.' + tq))
        sz = head_size(tu)
        if 0 < sz < 12_000_000:
            hit = (tq, tu, sz)
            break
    print('%-64s %4dx%-4d %s' % (title[:64], w, h, (hit[0] + ' ' + ('%.1fMB' % (hit[2]/1e6))) if hit else 'no usable transcode'), flush=True)
    if hit:
        found.append({'title': title, 'url': hit[1], 'size': hit[2], 'tier': hit[0], 'w': w, 'h': h})

json.dump(found, open(ROOT + '/media/found.json', 'w'), indent=1)
print('\nusable:', len(found))
print('DONE')
