#!/usr/bin/env python3
"""Fetch real CC-licensed footage from Wikimedia Commons for the RTSP source farm.
No API key. Prefers 720p/480p VP9 transcodes to keep size/time bounded."""
import json, urllib.request, urllib.parse, hashlib, os, time, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = ROOT + '/media/raw'
os.makedirs(OUT, exist_ok=True)
UA = {'User-Agent': 'rtsp-vision-pipeline-dev/0.1 (source farm builder)'}

TOPICS = [
    ('cam01_traffic', 'traffic jam cars aerial'),
    ('cam02_highway', 'highway traffic cars drone'),
    ('cam03_citystreet', 'city street cars driving'),
    ('cam04_pedestrians', 'pedestrians crossing street'),
    ('cam05_factory', 'factory assembly line machine'),
    ('cam06_warehouse', 'warehouse shelves interior'),
    ('cam07_forklift', 'forklift pallet warehouse'),
    ('cam08_construction', 'construction site excavator'),
    ('cam09_port', 'port container crane ship'),
    ('cam10_train', 'train station platform crowd'),
    ('cam11_parking', 'parking lot cars aerial'),
    ('cam12_roundabout', 'roundabout traffic aerial'),
    ('cam13_subway', 'subway metro train platform'),
    ('cam14_roadwork', 'road work asphalt paving'),
    ('cam15_ruralroad', 'country road cars'),
    ('cam16_nighttraffic', 'night city traffic lights'),
]

def api(params):
    url = 'https://commons.wikimedia.org/w/api.php?' + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=25) as r:
        return json.load(r)

def md5_hash(fn):
    return hashlib.md5(fn.encode('utf-8')).hexdigest()

def head_size(url):
    try:
        req = urllib.request.Request(url, headers=UA, method='HEAD')
        with urllib.request.urlopen(req, timeout=15) as r:
            return int(r.headers.get('content-length', '0'))
    except Exception:
        return -1

candidates, seen = [], set()
for tag, q in TOPICS:
    try:
        d = api({'action': 'query', 'format': 'json', 'generator': 'search',
                 'gsrsearch': q + ' filetype:video', 'gsrlimit': '10', 'gsrnamespace': '6',
                 'prop': 'imageinfo', 'iiprop': 'url|size|mime'})
    except Exception as e:
        print('[%s] search ERR %r' % (tag, e)[:150], flush=True); continue
    pages = d.get('query', {}).get('pages', {})
    got = None
    for p in sorted(pages.values(), key=lambda x: -(x.get('imageinfo', [{}])[0].get('width') or 0)):
        ii = p.get('imageinfo', [{}])[0]
        w, h = ii.get('width') or 0, ii.get('height') or 0
        fn = p.get('title', '').replace('File:', '').replace(' ', '_')
        if w < 1200 or fn in seen or not ii.get('url'):
            continue
        h32 = md5_hash(fn)
        base = 'https://upload.wikimedia.org/wikipedia/commons/transcoded/%s/%s/%s' % (h32[0], h32[:2], urllib.parse.quote(fn))
        for tq in ('720p.vp9.webm', '480p.vp9.webm'):
            tu = '%s/%s' % (base, urllib.parse.quote(fn + '.' + tq))
            sz = head_size(tu)
            if 0 < sz < 9_500_000:
                got = {'tag': tag, 'title': p.get('title'), 'url': tu, 'size': sz,
                       'orig_w': w, 'orig_h': h, 'tier': tq}
                seen.add(fn)
                break
        if got:
            break
    if got:
        candidates.append(got)
        print('[%s] OK %s (%d KB, %dx%d, %s)' % (tag, got['title'][:52], got['size'] // 1024, got['orig_w'], got['orig_h'], got['tier']), flush=True)
    else:
        print('[%s] no candidate >=1200w under 9.5MB' % tag, flush=True)
    time.sleep(0.3)

json.dump(candidates, open(ROOT + '/media/candidates.json', 'w'), indent=1)
print('\nsearched: %d candidates' % len(candidates), flush=True)

ok = 0
for c in candidates:
    dst = os.path.join(OUT, c['tag'] + '.webm')
    if os.path.exists(dst) and os.path.getsize(dst) == c['size']:
        ok += 1; continue
    try:
        req = urllib.request.Request(c['url'], headers=UA)
        with urllib.request.urlopen(req, timeout=180) as r:
            data = r.read()
        open(dst, 'wb').write(data)
        ok += 1
        print('dl %s: %d KB' % (c['tag'], len(data) // 1024), flush=True)
    except Exception as e:
        print('dl %s ERR %r' % (c['tag'], e)[:140], flush=True)
print('DOWNLOADED %d/%d' % (ok, len(candidates)), flush=True)
print('DONE', flush=True)
