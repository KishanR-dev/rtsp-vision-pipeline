#!/usr/bin/env python3
"""Stage 2: harvest more real CC clips from Commons with polite backoff.
Uses the iiprop=transcode listing to learn which bitrate tiers exist before HEADing."""
import json, urllib.request, urllib.parse, hashlib, os, time, random

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RAW = ROOT + '/media/raw'
os.makedirs(RAW, exist_ok=True)
UA = {'User-Agent': 'rtsp-vision-pipeline-dev/0.1 (source farm builder, single user)'}
LOG = ROOT + '/logs/fetch_more.log'

def log(m):
    open(LOG, 'a').write(m + '\n')

def api(params, tries=4):
    url = 'https://commons.wikimedia.org/w/api.php?' + urllib.parse.urlencode(params)
    for k in range(tries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 429:
                wait = 12 * (k + 1)
                log('429 search, backoff %ds' % wait); time.sleep(wait)
            else:
                log('HTTPError %s' % e.code); return None
        except Exception as e:
            log('api err %r' % e); time.sleep(5)
    return None

def head(url, tries=3):
    for k in range(tries):
        try:
            req = urllib.request.Request(url, headers=UA, method='HEAD')
            with urllib.request.urlopen(req, timeout=20) as r:
                return int(r.headers.get('content-length', '0'))
        except urllib.error.HTTPError as e:
            if e.code == 429:
                time.sleep(15 * (k + 1)); continue
            return -1
        except Exception:
            time.sleep(4)
    return -1

def md5h(s):
    return hashlib.md5(s.encode()).hexdigest()

TOPICS = [
    ('cam02_highway', 'cars driving highway 1080'),
    ('cam03_citystreet', 'city street traffic cars 1080'),
    ('cam04_pedestrians', 'people walking sidewalk city 1080'),
    ('cam05_factory', 'factory production line machine 1080'),
    ('cam06_construction', 'excavator construction site 1080'),
    ('cam07_parking', 'parking lot cars 1080'),
    ('cam08_roundabout', 'roundabout aerial traffic 1080'),
    ('cam09_port', 'container port crane 1080'),
    ('cam10_trainstation', 'railway station platform train 1080'),
    ('cam11_night', 'night city street cars 1080'),
    ('cam12_tram', 'tram street city 1080'),
    ('cam13_bridge', 'bridge traffic cars 1080'),
]

found = json.load(open(ROOT + '/media/found.json')) if os.path.exists(ROOT + '/media/found.json') else []
found = [f for f in found if 'tag' in f and 'url' in f]
seen_titles = {f['title'] for f in found if 'title' in f}

for tag, q in TOPICS:
    if tag in [f['tag'] for f in found]:
        continue
    d = api({'action': 'query', 'format': 'json', 'generator': 'search',
             'gsrsearch': q + ' filetype:video', 'gsrlimit': '12', 'gsrnamespace': '6',
             'prop': 'imageinfo', 'iiprop': 'url|size|mime|transcode'})
    time.sleep(6)
    if not d:
        log('%s: search failed' % tag); continue
    pages = sorted(d.get('query', {}).get('pages', {}).values(),
                   key=lambda x: -(x.get('imageinfo', [{}])[0].get('width') or 0))
    got = None
    for p in pages:
        ii = (p.get('imageinfo') or [{}])[0]
        title = p.get('title', '')
        w, h = ii.get('width') or 0, ii.get('height') or 0
        fn = title.replace('File:', '').replace(' ', '_')
        if w < 1200 or title in seen_titles:
            continue
        h32 = md5h(fn)
        base = 'https://upload.wikimedia.org/wikipedia/commons/transcoded/%s/%s/%s' % (h32[0], h32[:2], urllib.parse.quote(fn))
        tiers = [t for t in (ii.get('transcode') or []) if t.get('status') == 'done' and 'vp9' in (t.get('type') or '')]
        want = {'720p': None, '480p': None, '360p': None}
        for t in tiers:
            ty = t.get('type', '')
            for k in want:
                if ty.startswith(k):
                    want[k] = '%s/%s' % (base, urllib.parse.quote(fn + '.' + ty + '.webm'))
        for k in ('720p', '480p', '360p'):
            if not want[k]:
                continue
            sz = head(want[k]); time.sleep(1.2)
            if 0 < sz < 11_000_000:
                got = {'tag': tag, 'title': title, 'url': want[k], 'size': sz, 'tier': k, 'w': w, 'h': h}
                break
        if got:
            break
    if got:
        found.append(got); seen_titles.add(got['title'])
        log('%s: OK %s %s %.1fMB' % (tag, got['title'][:50], got['tier'], got['size'] / 1e6))
    else:
        log('%s: none' % tag)
    json.dump(found, open(ROOT + '/media/found.json', 'w'), indent=1)

log('searches done: %d candidates' % len(found))
for f in found:
    dst = os.path.join(RAW, f['tag'] + '.webm')
    if os.path.exists(dst) and abs(os.path.getsize(dst) - f['size']) < 1024:
        continue
    try:
        req = urllib.request.Request(f['url'], headers=UA)
        with urllib.request.urlopen(req, timeout=240) as r:
            data = r.read()
        open(dst, 'wb').write(data)
        log('dl %s %dKB' % (f['tag'], len(data) // 1024))
    except Exception as e:
        log('dl %s ERR %r' % (f['tag'], e)[:120])
    time.sleep(2)
log('ALL DONE: %d files' % len(found))
print('DONE')
