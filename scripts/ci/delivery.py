"""Independent successful-package delivery; failures go only to Serv00.
No live-feed writes. Never print auth headers, environment dumps or signed URLs.
"""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode, quote
from urllib.request import Request, build_opener, HTTPRedirectHandler
from urllib.error import HTTPError
import zipfile
from concurrent.futures import ThreadPoolExecutor

ROOT = Path(__file__).resolve().parents[2]
REPO = os.environ.get('GITHUB_REPOSITORY', 'aleri69/prices')
DIST = ROOT / 'build/ci-dist'
META_KEYS = ('GITHUB_RUN_ID','GITHUB_RUN_ATTEMPT','GITHUB_RUN_NUMBER','GITHUB_SHA','GITHUB_REF_NAME','GITHUB_WORKFLOW','GITHUB_JOB','GITHUB_REPOSITORY')
SECRET_KEYS = ('SERV00_UPLOAD_TOKEN','SERV00_UPLOAD_URL','CI_RELEASE_GITHUB_TOKEN','GH_TOKEN','GITHUB_TOKEN','PRICES_MIRROR_TOKEN','KEYSTORE_B64','BAHA_RELEASE_STORE_PASSWORD','BAHA_RELEASE_KEY_PASSWORD')


def metadata():
    return {k: os.environ[k] for k in META_KEYS if k in os.environ}


def redact(data: bytes) -> bytes:
    # Preserve all available output except actual credential values. GitHub Actions
    # may already mask secrets and omit/truncate provider-owned console data.
    for name in SECRET_KEYS:
        value = os.environ.get(name)
        if value:
            data = data.replace(value.encode(), b'[REDACTED]')
    return data


def clean_id(value):
    return re.sub(r'[^a-zA-Z0-9._-]', '_', value)[:100] or 'local'


def run_id():
    return clean_id(os.environ.get('GITHUB_RUN_ID', 'local')) + '-' + clean_id(os.environ.get('GITHUB_RUN_ATTEMPT', '0'))


def tag():
    return 'prices-v16-ci-' + run_id()


def endpoint(value):
    u = urlsplit(value)
    if u.scheme != 'https' or not u.hostname or u.username or u.password or u.fragment:
        raise ValueError('SERV00_UPLOAD_URL must be authenticated HTTPS endpoint without embedded credentials')
    query = [(k, v) for k, v in parse_qsl(u.query, keep_blank_values=True) if k != 'api']
    query.append(('api', 'upload'))
    return urlunsplit((u.scheme, u.netloc, u.path or '/ci.php', urlencode(query), ''))


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def upload_serv00(path, *, failure=False):
    if not os.environ.get('SERV00_UPLOAD_URL') or not os.environ.get('SERV00_UPLOAD_TOKEN'):
        raise RuntimeError('Missing SERV00_UPLOAD_URL or SERV00_UPLOAD_TOKEN secret')
    env = os.environ.copy()
    env.update({'GITHUB_REPOSITORY': REPO, 'BH_CHUNK_PROBE':'true',
                'BH_TAG':('failed-' if failure else '') + tag(),
                'BH_SOURCE':'github-actions-diagnostics' if failure or path.name.endswith(('-reports.zip','-full-logs.zip')) else 'github-actions'})
    for k in META_KEYS: env.setdefault(k, '')
    if env.get('TARGET_RUN'): env['GITHUB_RUN_ID'] = env['TARGET_RUN']
    if env.get('TARGET_ATTEMPT'): env['GITHUB_RUN_ATTEMPT'] = env['TARGET_ATTEMPT']
    helper = Path(__file__).with_name('buildhub') / 'serv00-ci.sh'
    result = subprocess.run(['bash',str(helper),'upload',str(path.resolve())],env=env,capture_output=True,timeout=1800)
    detail = redact(result.stdout + b'\n' + result.stderr).decode(errors='replace')
    print(detail,flush=True)
    if not failure and not path.name.endswith('-reports.zip') and not path.name.endswith('-full-logs.zip'):
        logdir = ROOT / ('app/build/diagnostics' if (ROOT/'app').is_dir() else 'build/ci-logs')
        logdir.mkdir(parents=True,exist_ok=True)
        with (logdir / ('delivery-'+clean_id(path.name)+'.log')).open('a',encoding='utf-8') as out: out.write(detail+'\n')
    if result.returncode:
        raise RuntimeError(f'BuildHub upload failed (exit {result.returncode}); {detail[-1600:]}')
    if 'Verified Serv00 upload receipt:' not in detail:
        raise RuntimeError('BuildHub did not confirm artifact ID, size and SHA-256')


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def github_request(url, method='GET', data=None, content_type='application/json', *, token=None):
    u = urlsplit(url)
    if u.scheme != 'https' or u.netloc not in {'api.github.com', 'uploads.github.com'}:
        raise ValueError('Unexpected GitHub API host')
    token = token or os.environ.get('CI_RELEASE_GITHUB_TOKEN') or os.environ.get('GITHUB_TOKEN')
    if not token:
        raise ValueError('Missing GitHub release credentials')
    headers = {'Authorization': 'Bearer ' + token, 'Accept': 'application/vnd.github+json', 'X-GitHub-Api-Version':'2022-11-28', 'Content-Type':content_type, 'User-Agent':'BahaBar-GitHub-Actions'}
    with build_opener(NoRedirect()).open(Request(url, method=method, data=data, headers=headers), timeout=90) as response:
        return json.load(response)


def upload_github(paths):
    base = f'https://api.github.com/repos/{REPO}/releases'
    sha = os.environ.get('GITHUB_SHA', '')
    if not re.fullmatch('[0-9a-fA-F]{40}', sha):
        raise ValueError('Missing or invalid commit SHA')
    # Prefer the configured PAT, then use the repository-scoped Actions token.
    # Only fall back on a definitively rejected create, never after asset writes.
    configured=os.environ.get('CI_RELEASE_GITHUB_TOKEN','').strip()
    native=os.environ.get('GITHUB_TOKEN','').strip()
    token=configured or native
    if not token: raise RuntimeError('Missing CI_RELEASE_GITHUB_TOKEN and GITHUB_TOKEN')
    payload=json.dumps({'tag_name':tag(),'target_commitish':sha,'name':tag(),'body':'Validated Python source and offline dashboard; not a live snapshot.','draft':True,'prerelease':True}).encode()
    try:
        info=github_request(base,'POST',payload,token=token)
    except HTTPError as exc:
        if exc.code not in {401,403,404} or not configured or not native or native==configured: raise
        print(f'GitHub configured token rejected (HTTP {exc.code}); using repository-scoped Actions token',flush=True)
        token=native
        info=github_request(base,'POST',payload,token=token)
    upload_url = info['upload_url'].split('{',1)[0]
    errors = []
    for path in paths:
        try:
            asset = github_request(upload_url + '?name=' + quote(path.name, safe=''), 'POST', path.read_bytes(), 'application/octet-stream', token=token)
            if asset.get('state') != 'uploaded' or asset.get('size') != path.stat().st_size:
                raise RuntimeError('GitHub receipt mismatch')
            if asset.get('digest') and asset['digest'] != 'sha256:' + digest(path):
                raise RuntimeError('GitHub asset checksum mismatch')
            print('GitHub accepted', path.name)
        except Exception as exc:
            print('GitHub asset failed:', path.name, type(exc).__name__, getattr(exc, 'code', ''))
            errors.append(path.name)
    if errors:
        raise RuntimeError('Incomplete draft; not published')
    released=github_request(base + '/' + str(int(info['id'])), 'PATCH', b'{"draft":false}', token=token)
    if released.get('draft') is not False: raise RuntimeError('Release publication not confirmed')


def verified_outputs():
    manifest = DIST / 'SHA256SUMS.txt'
    if not manifest.is_file() or manifest.is_symlink():
        raise ValueError('Missing or unsafe checksum manifest')
    paths = []
    for line in manifest.read_text().splitlines():
        expected, name = line.split('  ', 1)
        if name != Path(name).name or name == manifest.name or not re.fullmatch('[0-9a-f]{64}', expected):
            raise ValueError('Invalid manifest')
        p = DIST / name
        if not p.is_file() or p.is_symlink() or digest(p) != expected or p in paths:
            raise ValueError('Artifact checksum mismatch')
        paths.append(p)
    if {p.name for p in paths} != {'AASoftIR-prices-v16-Complete-Source.zip','prices-v16-offline-dashboard-example.html'}:
        raise ValueError('Missing/unexpected build output')
    return paths + [manifest]


def deliver_success():
    if os.environ.get('CI_DELIVER','false').lower() != 'true':
        print('Delivery disabled (test mode or non-main branch).')
        return
    if REPO.lower() != 'aleri69/prices':
        print('Delivery skipped: unexpected repository identity.')
        return
    try:
        paths = verified_outputs()
    except Exception as exc:
        print('Delivery skipped: invalid build manifest', type(exc).__name__)
        return
    def serv00():
        ok = True
        for path in paths:
            try:
                upload_serv00(path)
            except Exception as exc:
                ok = False
                print('Serv00 failed:', path.name, type(exc).__name__, str(exc) if isinstance(exc, RuntimeError) else '', flush=True)
        return ok

    def github():
        try:
            upload_github(paths)
            return True
        except Exception as exc:
            print('GitHub delivery failed:', type(exc).__name__, getattr(exc,'code',''), flush=True)
            return False

    # Start both destinations immediately. Each is isolated even when the other
    # has an HTTP failure or waits for its own bounded network timeout.
    with ThreadPoolExecutor(max_workers=2) as pool:
        serv = pool.submit(serv00)
        gh = pool.submit(github)
        serv_ok, gh_ok = serv.result(), gh.result()
    outcome='BOTH' if serv_ok and gh_ok else 'SERV00_ONLY' if serv_ok else 'GITHUB_ONLY' if gh_ok else 'NEITHER'
    print('Delivery outcome:', outcome)
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'],'a') as out: print('Delivery outcome: '+outcome,file=out)
    return outcome


def bundle_failure(directory, suffix, extra=None):
    out = Path(tempfile.mkdtemp()) / f'prices-failure-{run_id()}-{suffix}.zip'
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('run-metadata.json', redact(json.dumps(metadata(), indent=2).encode()))
        if extra is not None:
            z.writestr('collection-status.json', redact(json.dumps(extra, indent=2).encode()))
        for p in sorted(Path(directory).rglob('*')):
            if p.is_file() and not p.is_symlink():
                z.writestr(p.relative_to(directory).as_posix(), redact(p.read_bytes()))
    return out


def send_failure(directory, suffix, extra=None):
    archive = bundle_failure(directory, suffix, extra)
    try:
        upload_serv00(archive, failure=True)
        return True
    except Exception as exc:
        print('Failure diagnostics upload failed:', type(exc).__name__, str(exc) if isinstance(exc, RuntimeError) else '')
        return False
    finally:
        archive.unlink(missing_ok=True)
        archive.parent.rmdir()


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in {'success','failure','report'}:
        raise SystemExit('Usage: delivery.py success|failure|report')
    if sys.argv[1] == 'success':
        try:
            result=deliver_success()
            if result != 'BOTH': raise SystemExit(1)
        except Exception as exc:
            # Delivery failure does not change the successful build result.
            print('Delivery could not complete:', type(exc).__name__)
            raise SystemExit(1)
    elif sys.argv[1] == 'report':
        directory = ROOT / ('app/build/ci-logs' if (ROOT/'app').is_dir() else 'build/ci-logs')
        archive = bundle_failure(directory, 'reports', {'job_status':os.environ.get('JOB_STATUS','unknown')})
        try: upload_serv00(archive)
        finally:
            archive.unlink(missing_ok=True); archive.parent.rmdir()
    else:
        ok = send_failure(ROOT / 'build/ci-logs', 'runner', {'limitations':['Only local build step output/files are available inside runner; completed-run collector handles setup/checkout/step console output.']})
        if not ok:
            raise SystemExit(1)

if __name__ == '__main__':
    main()
