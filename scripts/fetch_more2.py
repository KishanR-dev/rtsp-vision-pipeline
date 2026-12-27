#!/usr/bin/env python3
"""Stage-2 harvest: Commons transcode URL patterns + ranged-GET size probe.
HEAD is rate-limited on thumb/upload servers; a Range: bytes=0-0 GET works."""
import json, urllib.request, urllib.parse, hashlib, os, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RAW = ROOT + '/media/raw'
os.makedirs(RAW, exist_ok=True)
UA = {'User-Agent': 'rtsp-vision-pipeline-dev/0.1 (source farm builder, single user)'}
LOG = ROOT + '/logs/fetch_more.log'

def log(m):
    with open(LOG, 'a') as f:
        f.write(time.strftime('%H:%M:%S ') + m + '\n')

def api(params, tries=5):
    url = 'https://commons.wikimedia.org/w/api.php?' + urllib.parse.urlencode(params)
    for k in range(tries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 429:
                w = 15 * (k + 1); log('429 api backoff %ds' % w); time.sleep(w)
            else:
                log('api HTTP %s' % e.code); return None
        except Exception as e:
            log('api err %r' % e); time.sleep(5)
    return None

def md5h(s):
    return hashlib.md5(s.encode()).hexdigest()

def size_probe(url):
    """Ranged GET for total size via Content-Range. Returns bytes or -1."""
    for k in range(3):
        try:
            req = urllib.request.Request(url, headers=dict(UA, Range='bytes=0-0'))
            with urllib.request.urlopen(req, timeout=20) as r:
                cr = r.headers.get('content-range')  # bytes 0-0/12345
                if cr and '/' in cr:
                    return int(cr.split('/')[-1])
                cl = r.headers.get('content-length')
                return int(cl) if cl else -1
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return -1
            if e.code == 429:
                w = 20 * (k + 1); log('429 probe backoff %ds' % w); time.sleep(w); continue
            return -1
        except Exception:
            time.sleep(5)
    return -1

def turl(fn, tier):
    h = md5h(fn)
    return 'https://upload.wikimedia.org/wikipedia/commons/transcoded/%s/%s/%s/%s.%s.vp9.webm' % (
        h[0], h[:2], urllib.parse.quote(fn), urllib.parse.quote(fn), tier)

# titles already discovered by stage-1 searches (broad categories that exist on Commons)
POOL = {
    'cam02_highway': ['File:Aerial view of traffic on a highway.webm', 'File:Highway traffic in Pune, India.webm'],
    'cam03_citystreet': ['File:Walking in BRISTOL - UK - 4K 60fps (UHD).webm'],
    'cam04_pedestrians': ['File:Times Square, New York City 2023.webm'],
    'cam05_factory': ['File:Elite Factory in Nazareth Illit video 4.ogv'],
    'cam06_warehouse': [],
    'cam07_parking': [],
    'cam11_night': [],
    'cam12_tram': [],
    'cam14_ship': [],
}

# 1) batched titles info
entries = []
all_titles = [t for ts in POOL.values() for t in ts]
if all_titles:
    d = api({'action': 'query', 'format': 'json', 'titles': '|'.join(all_titles),
             'prop': 'imageinfo', 'iiprop': 'url|size|mime'})
    info = {p['title']: (p.get('imageinfo') or [{}])[0] for p in d.get('query', {}).get('pages', {}).values()} if d else {}
else:
    info = {}

# 2) more searches, one per topic, generous backoff
EXTRA = [
    ('cam06_warehouse', 'warehouse shelves boxes'),
    ('cam07_parking', 'parking lot cars'),
    ('cam11_night', 'night city traffic'),
    ('cam12_tram', 'tram moving street'),
    ('cam14_ship', 'container ship port'),
]
for tag, q in EXTRA:
    d = api({'action': 'query', 'format': 'json', 'generator': 'search',
             'gsrsearch': q + ' filetype:video', 'gsrlimit': '10', 'gsrnamespace': '6',
             'prop': 'imageinfo', 'iiprop': 'url|size|mime'})
    time.sleep(8)
    if not d:
        continue
    for p in sorted(d.get('query', {}).get('pages', {}).values(),
                    key=lambda x: -(x.get('imageinfo', [{}])[0].get('width') or 0)):
        ii = (p.get('imageinfo') or [{}])[0]
        if (ii.get('width') or 0) >= 1200:
            POOL.setdefault(tag, []).append(p['title'])
            info[p['title']] = ii
            break

# 3) probe transcode tiers for every candidate title, pick smallest <=11MB
found = json.load(open(ROOT + '/media/found.json')) if os.path.exists(ROOT + '/media/found.json') else []
have_tags = {f['tag'] for f in found}
for tag, titles in POOL.items():
    if tag in have_tags:
        continue
    for title in titles[:3]:
        ii = info.get(title, {})
        fn = title.replace('File:', '').replace(' ', '_')
        for tier in ('720p', '480p', '360p'):
            u = turl(fn, tier)
            sz = size_probe(u)
            time.sleep(2)
            if sz > 0 and sz <= 11_000_000:
                found.append({'tag': tag, 'title': title, 'url': u, 'size': sz,
                              'tier': tier, 'w': ii.get('width'), 'h': ii.get('height')})
                have_tags.add(tag)
                log('%s: %s %s %.1fMB' % (tag, title[:56], tier, sz / 1e6))
                break
            elif sz > 11_000_000:
                log('%s: %s %s too big %.1fMB' % (tag, title[:44], tier, sz / 1e6))
                break  # smaller tiers would only shrink; 480 next loop anyway
        if tag in have_tags:
            break
json.dump(found, open(ROOT + '/media/found.json', 'w'), indent=1)
log('probed: %d entries' % len(found))

# 4) download anything missing on disk
for f in found:
    dst = os.path.join(RAW, f['tag'] + '.webm')
    if os.path.exists(dst) and abs(os.path.getsize(dst) - f['size']) < 2048:
        continue
    for k in range(3):
        try:
            req = urllib.request.Request(f['url'], headers=UA)
            with urllib.request.urlopen(req, timeout=240) as r:
                data = r.read()
            open(dst, 'wb').write(data)
            log('dl %s %.1fMB' % (f['tag'], len(data) / 1e6))
            break
        except urllib.error.HTTPError as e:
            if e.code == 429:
                time.sleep(30 * (k + 1))
            else:
                log('dl %s HTTP %s' % (f['tag'], e.code)); break
        except Exception as e:
            log('dl %s err %r' % (f['tag'], e)[:100]); time.sleep(10)
    time.sleep(3)
log('ALL DONE: files on disk = %d' % len([x for x in os.listdir(RAW) if x.endswith(('.webm', '.mp4'))]))
