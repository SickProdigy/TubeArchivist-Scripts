"""Channel cleanup: preview, persist native ignore records, delete through TA API."""
from concurrent.futures import ThreadPoolExecutor
from manager import imports
import base64
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.request import Request, urlopen
from urllib.error import HTTPError

DATA = Path(os.environ.get('DATA_DIR', '/data'))
LOCK = threading.Lock()
CSRF = secrets.token_urlsafe(32)
ID = re.compile(r'^[A-Za-z0-9_-]{11}$')


def request(base, path, method='GET', body=None, auth=None):
    headers = {'Content-Type': 'application/json'}
    if auth:
        headers['Authorization'] = auth
    req = Request(base.rstrip('/') + '/' + path, data=None if body is None else json.dumps(body).encode(), headers=headers, method=method)
    with urlopen(req, timeout=120) as response:
        raw = response.read()
        return json.loads(raw) if raw else None


def es(path, method='GET', body=None):
    auth = base64.b64encode((os.environ.get('ELASTIC_USER', 'elastic') + ':' + os.environ['ELASTIC_PASSWORD']).encode()).decode()
    return request(os.environ['ES_URL'], path, method, body, 'Basic ' + auth)


def ta(path, method='GET'):
    return request(os.environ['TA_URL'], path, method, auth='Token ' + os.environ['TA_TOKEN'])


def search(index, query):
    """Complete results using search_after; never silently truncate a batch."""
    body = {'size': 500, 'query': query, 'sort': [{'youtube_id': 'asc'}] if index == 'ta_video' else [{'channel_id': 'asc'}]}
    rows = []
    while True:
        hits = es(index + '/_search', 'POST', body)['hits']['hits']
        rows.extend(h['_source'] for h in hits)
        if len(hits) < 500:
            return rows
        body['search_after'] = hits[-1]['sort']


def channel_inventory():
    """Exact per-channel aggregates, including channels with no archived videos."""
    channels = {v['channel_id']: dict(id=v['channel_id'], name=v['channel_name'],
                subscribed=bool(v.get('channel_subscribed')), active=v.get('channel_active'),
                doc_count=0, media_size=0, duration=0,
                **{f'{kind}_{metric}': 0 for kind in ('streams', 'shorts', 'mixed')
                   for metric in ('count', 'size', 'duration', 'percent')})
                for v in search('ta_channel', {'match_all': {}})}
    composite = {'size': 500, 'sources': [{'channel': {'terms': {'field': 'channel.channel_id'}}}]}
    while True:
        body = {'size': 0, 'aggs': {'channels': {'composite': composite, 'aggs': {
            'media_size': {'sum': {'field': 'media_size'}},
            'duration': {'sum': {'field': 'player.duration'}},
            'types': {'filters': {'filters': {kind: {'term': {'vid_type': kind}}
                      for kind in ('streams', 'shorts')}}, 'aggs': {
                'media_size': {'sum': {'field': 'media_size'}},
                'duration': {'sum': {'field': 'player.duration'}}}},
            'name': {'top_hits': {'size': 1, '_source': ['channel.channel_name']}}
        }}}}
        result = es('ta_video/_search', 'POST', body)['aggregations']['channels']
        for bucket in result['buckets']:
            cid = bucket['key']['channel']
            fallback = bucket['name']['hits']['hits'][0]['_source']['channel']['channel_name']
            row = channels.setdefault(cid, dict(id=cid, name=fallback, subscribed=False, active=None))
            row.update(doc_count=bucket['doc_count'], media_size=int(bucket['media_size']['value']),
                       duration=int(bucket['duration']['value']))
            for kind in ('streams', 'shorts'):
                typed = bucket['types']['buckets'][kind]
                row.update({f'{kind}_count': typed['doc_count'],
                            f'{kind}_size': int(typed['media_size']['value']),
                            f'{kind}_duration': int(typed['duration']['value'])})
            for metric in ('count', 'size', 'duration'):
                row[f'mixed_{metric}'] = row[f'streams_{metric}'] + row[f'shorts_{metric}']
            for kind in ('streams', 'shorts', 'mixed'):
                row[f'{kind}_percent'] = 100 * row[f'{kind}_count'] / row['doc_count'] if row['doc_count'] else 0
        if not result.get('after_key') or not result['buckets']:
            break
        composite['after'] = result['after_key']
    return list(channels.values())


def dashboard():
    """Fetch native archive statistics independently so one failure stays local."""
    sections = ('video', 'channel', 'playlist', 'download', 'watch', 'downloadhist')
    result = {'generated': int(time.time()), 'errors': {}}
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = {name: pool.submit(ta, f'api/stats/{name}/') for name in sections}
        jobs['channels'] = pool.submit(channel_inventory)
        for name, job in jobs.items():
            try:
                result[name] = job.result()
            except Exception:
                result[name] = None
                result['errors'][name] = 'Unavailable; try refreshing.'
    return result


def channel_customizations(channel_id):
    """Expose only supported channel settings, resolving global inheritance."""
    if not re.fullmatch(r'UC[A-Za-z0-9_-]{22}', channel_id):
        raise ValueError('Invalid channel ID')
    channel = ta(f'api/channel/{channel_id}/')
    try:
        config = ta('api/appsettings/config/')
        config_available = True
    except Exception:
        config = {}
        config_available = False
    overwrites = channel.get('channel_overwrites') or {}
    fields = [
        ('subscriptions_channel_size', 'Video scan limit', 'subscriptions', 'channel_size', 'scan'),
        ('subscriptions_live_channel_size', 'Stream scan limit', 'subscriptions', 'live_channel_size', 'scan'),
        ('subscriptions_shorts_channel_size', 'Shorts scan limit', 'subscriptions', 'shorts_channel_size', 'scan'),
        ('download_format', 'Download format', 'downloads', 'format', 'format'),
        ('autodelete_days', 'Auto-delete watched', 'downloads', 'autodelete_days', 'days'),
        ('index_playlists', 'Index channel playlists', None, None, 'boolean'),
        ('integrate_sponsorblock', 'SponsorBlock', 'downloads', 'integrate_sponsorblock', 'boolean'),
    ]
    rows = []
    for key, label, section, global_key, kind in fields:
        override = overwrites.get(key)
        # TA treats an empty download-format override as global fallback.
        customized = bool(override) if kind == 'format' else override is not None
        available = config_available if section else True
        global_value = config.get(section, {}).get(global_key) if section else False
        rows.append(dict(key=key, label=label, kind=kind, override=override,
                         customized=customized, global_value=global_value,
                         global_available=available,
                         effective=override if customized else global_value,
                         source='channel' if customized else ('global' if section else 'default') if available else 'unavailable'))
    public = os.environ.get('TA_PUBLIC_URL', '').rstrip('/')
    url = f'{public}/channel/{channel_id}/' if public.startswith(('https://', 'http://')) else None
    return dict(id=channel_id, name=channel['channel_name'], subscribed=channel.get('channel_subscribed', False),
                settings=rows, global_available=config_available, url=url)


def preview(filters):
    channel = filters.get('channel', '')
    if not re.fullmatch(r'UC[A-Za-z0-9_-]{22}', channel):
        raise ValueError('Select a channel')
    clauses = [{'term': {'channel.channel_id': channel}}]
    kind = filters.get('type', '')
    if kind:
        if kind not in ('videos', 'streams', 'shorts', 'streams_shorts'):
            raise ValueError('Invalid video type')
        clauses.append({'terms': {'vid_type': ['streams', 'shorts']}} if kind == 'streams_shorts'
                       else {'term': {'vid_type': kind}})
    hours = float(filters.get('hours') or 0)
    if not 0 <= hours <= 10000:
        raise ValueError('Invalid duration')
    if hours:
        clauses.append({'range': {'player.duration': {'gt': hours * 3600}}})
    rows = search('ta_video', {'bool': {'filter': clauses}})
    rows.sort(key=lambda v: v['player']['duration'], reverse=True)
    return rows


def save(name, value):
    DATA.mkdir(parents=True, exist_ok=True)
    target = DATA / name
    tmp = target.with_suffix('.tmp')
    tmp.write_text(json.dumps(value, indent=2))
    tmp.replace(target)


def ignore_record(v):
    return dict(youtube_id=v['youtube_id'], channel_id=v['channel']['channel_id'],
                channel_name=v['channel']['channel_name'], channel_indexed=True,
                duration=v['player'].get('duration_str', str(v['player']['duration'])),
                published=v.get('published'), timestamp=int(time.time()), title=v['title'],
                vid_thumb_url=v.get('vid_thumb_url'), vid_type=v['vid_type'],
                status='ignore', auto_start=False)


def delete_ignored(v):
    """Persist and verify ignore BEFORE irreversible removal; fail closed."""
    vid = v['youtube_id']
    if not ID.fullmatch(vid):
        raise ValueError('Invalid video ID')
    es(f'ta_download/_doc/{vid}?refresh=true', 'PUT', ignore_record(v))
    if es(f'ta_download/_doc/{vid}')['_source']['status'] != 'ignore':
        raise RuntimeError('Ignore verification failed')
    try:
        ta(f'api/video/{vid}/', 'DELETE')
    except HTTPError as error:
        if error.code != 404:
            raise
    try:
        es(f'ta_video/_doc/{vid}')
    except HTTPError as error:
        if error.code != 404:
            raise
    else:
        raise RuntimeError('Video still indexed after deletion')
    if es(f'ta_download/_doc/{vid}')['_source']['status'] != 'ignore':
        raise RuntimeError('Ignore record missing after deletion')


def run_job(job):
    try:
        for v in job['videos']:
            if v['youtube_id'] in job['completed']:
                continue
            delete_ignored(v)
            job['completed'].append(v['youtube_id'])
            save(job['id'] + '.json', job)
        job['status'] = 'complete'
    except Exception as error:
        job['status'] = 'failed'
        job['error'] = type(error).__name__ + ': operation failed; inspect server logs and retained job before retry'
        print('Job', job['id'], 'failed:', type(error).__name__, flush=True)
    finally:
        save(job['id'] + '.json', job)
        LOCK.release()


def run_import_job(job):
    def progress(source):
        job['completed'].append(source)
        save(job['id'] + '.json', job)
    try:
        imports.apply(job['plan'], DATA / 'import-backups' / job['id'], progress)
        job['status'] = 'complete'
    except Exception as error:
        job['status'] = 'failed'
        job['error'] = str(error) if isinstance(error, (ValueError, PermissionError, FileExistsError, FileNotFoundError)) else 'Import operation failed; review the retained plan and backups.'
        print('Import job', job['id'], 'failed:', type(error).__name__, flush=True)
    finally:
        try:
            save(job['id'] + '.json', job)
        finally:
            LOCK.release()


class Handler(BaseHTTPRequestHandler):
    def reply(self, status, value, content_type='application/json'):
        raw = value.encode() if isinstance(value, str) else json.dumps(value).encode()
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(raw)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(raw)

    def authenticated(self):
        expected = 'Basic ' + base64.b64encode((os.environ['MANAGER_USER'] + ':' + os.environ['MANAGER_PASSWORD']).encode()).decode()
        if hmac.compare_digest(self.headers.get('Authorization', ''), expected):
            return True
        self.send_response(401)
        self.send_header('WWW-Authenticate', 'Basic realm="Tube Archivist Manager"')
        self.send_header('Content-Length', '0')
        self.end_headers()
        return False

    def do_GET(self):
        if not self.authenticated():
            return
        try:
            if self.path == '/':
                return self.reply(200, Path(__file__).with_name('index.html').read_text().replace('__CSRF__', CSRF), 'text/html; charset=utf-8')
            if self.path == '/imports':
                return self.reply(200, Path(__file__).with_name('imports.html').read_text().replace('__CSRF__', CSRF), 'text/html; charset=utf-8')
            if self.path == '/api/import/config':
                return self.reply(200, {'roots': list(imports.roots()), 'template': {
                    'description': None, 'categories': None, 'tags': None,
                    'thumbnail': None, 'view_count': None}})
            if self.path == '/api/dashboard':
                return self.reply(200, dashboard())
            if re.fullmatch(r'/api/channels/UC[A-Za-z0-9_-]{22}/customizations', self.path):
                return self.reply(200, channel_customizations(self.path.split('/')[3]))
            if self.path == '/api/channels':
                rows = search('ta_channel', {'match_all': {}})
                return self.reply(200, sorted([{'id': v['channel_id'], 'name': v['channel_name']} for v in rows], key=lambda v: v['name'].lower()))
            if re.fullmatch(r'/api/jobs/[a-f0-9]{32}', self.path):
                job = json.loads((DATA / (self.path.rsplit('/', 1)[1] + '.json')).read_text())
                return self.reply(200, {k: v for k, v in job.items() if k not in ('videos', 'plan')})
            self.reply(404, {'error': 'Not found'})
        except Exception:
            self.reply(502, {'error': 'Cannot load archive data'})

    def do_POST(self):
        if not self.authenticated():
            return
        if not hmac.compare_digest(self.headers.get('X-CSRF-Token', ''), CSRF):
            return self.reply(403, {'error': 'Reload the page before submitting'})
        try:
            size = int(self.headers.get('Content-Length', 0))
            if not 0 < size <= 1048576:
                raise ValueError('Invalid request size')
            body = json.loads(self.rfile.read(size))
            if self.path == '/api/import/browse':
                return self.reply(200, imports.browse(body.get('root'), body.get('path', '')))
            if self.path == '/api/import/preview':
                plan = imports.plan(body)
                batch = uuid.uuid4().hex
                save(batch + '.import-preview.json', {'created': time.time(), 'plan': plan})
                return self.reply(200, dict(batch=batch, **imports.summary(plan)))
            if self.path == '/api/import/run':
                batch = body.get('batch', '')
                if not re.fullmatch('[a-f0-9]{32}', batch):
                    raise ValueError('Preview the directory first')
                saved = json.loads((DATA / (batch + '.import-preview.json')).read_text())
                if time.time() - saved['created'] > 3600 or not saved['plan']['rows']:
                    raise ValueError('Preview is empty or expired; preview again')
                if not LOCK.acquire(blocking=False):
                    return self.reply(409, {'error': 'Another operation is running; wait for it to finish'})
                job = dict(id=uuid.uuid4().hex, kind='import', status='running', plan=saved['plan'],
                           completed=[], total=len(saved['plan']['rows']))
                job['backup'] = 'import-backups/' + job['id']
                try:
                    save(job['id'] + '.json', job)
                    threading.Thread(target=run_import_job, args=(job,), daemon=True).start()
                except Exception:
                    LOCK.release()
                    raise
                return self.reply(202, {'id': job['id']})
            if self.path == '/api/preview':
                rows = preview(body)
                batch = uuid.uuid4().hex
                save(batch + '.preview.json', {'created': time.time(), 'videos': rows})
                return self.reply(200, {'batch': batch, 'videos': [{'id': v['youtube_id'], 'title': v['title'], 'type': v['vid_type'], 'seconds': v['player']['duration'], 'bytes': v.get('media_size', 0)} for v in rows]})
            if self.path == '/api/delete':
                batch = body.get('batch', '')
                if not re.fullmatch('[a-f0-9]{32}', batch):
                    raise ValueError('Preview first')
                plan = json.loads((DATA / (batch + '.preview.json')).read_text())
                selected = body.get('ids', [])
                if not isinstance(selected, list) or not selected or any(not isinstance(v, str) for v in selected):
                    raise ValueError('Select videos')
                videos = [v for v in plan['videos'] if v['youtube_id'] in selected]
                if len(videos) != len(set(selected)) or time.time() - plan['created'] > 3600:
                    raise ValueError('Preview expired or selection invalid; preview again')
                if not LOCK.acquire(blocking=False):
                    return self.reply(409, {'error': 'A deletion batch is already running'})
                job = dict(id=uuid.uuid4().hex, status='running', videos=videos, completed=[], total=len(videos))
                try:
                    save(job['id'] + '.json', job)
                    threading.Thread(target=run_job, args=(job,), daemon=True).start()
                except Exception:
                    LOCK.release()
                    raise
                return self.reply(202, {'id': job['id']})
            self.reply(404, {'error': 'Not found'})
        except (ValueError, KeyError, FileNotFoundError, PermissionError) as error:
            message = str(error) if self.path.startswith('/api/import/') else 'Invalid request; reload and preview again'
            self.reply(400, {'error': message})
        except Exception:
            self.reply(502, {'error': 'Import request failed; check directory permissions.' if self.path.startswith('/api/import/') else 'Archive request failed; no deletion batch started'})


if __name__ == '__main__':
    # Refuse to start without explicit credentials.
    for key in ('MANAGER_USER', 'MANAGER_PASSWORD', 'ES_URL', 'ELASTIC_PASSWORD', 'TA_URL', 'TA_TOKEN'):
        if not os.environ.get(key):
            raise SystemExit('Missing configuration: ' + key)
    DATA.mkdir(parents=True, exist_ok=True)
    for path in DATA.glob('*.json'):
        job = json.loads(path.read_text())
        if job.get('status') == 'running':
            job['status'] = 'interrupted'
            job['error'] = ('Server restarted. Review the import plan and metadata backups before previewing again.'
                            if job.get('kind') == 'import' else 'Server restarted. Preview remaining videos to continue; completed IDs stay ignored.')
            save(path.name, job)
    ThreadingHTTPServer(('0.0.0.0', 8080), Handler).serve_forever()
