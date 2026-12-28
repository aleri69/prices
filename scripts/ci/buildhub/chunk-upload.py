#!/usr/bin/env python3
"""BuildHub chunk protocol 1 client. No dependencies except Python 3 and curl.
Exit 3 means the probe found a working direct-upload path; exit 4 unsupported.
No redirect, arbitrary response text, or secret is printed. All receipts verified.
"""
import argparse, hashlib, json, os, pathlib, re, subprocess, sys, tempfile, time, urllib.parse


class ClientError(Exception):
    pass


def digest(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def endpoint():
    u = urllib.parse.urlsplit(os.environ['SERV00_UPLOAD_URL'].strip())
    if u.scheme != 'https' or not u.hostname or u.username or u.password or u.fragment or u.query not in ('', 'api=upload'):
        raise ClientError('Expected HTTPS BuildHub endpoint, optionally ?api=upload')
    return urllib.parse.urlunsplit((u.scheme, u.netloc, u.path, '', ''))


def safe(s, pattern=r'[a-zA-Z0-9_.-]{1,80}'):
    token = os.environ.get('SERV00_UPLOAD_TOKEN', '')
    return s if isinstance(s, str) and re.fullmatch(pattern, s) and (not token or token not in s) else 'unknown'


def diagnose(route, status, data):
    code = safe(data.get('code'))
    rid = safe(data.get('request_id'), r'[a-f0-9]{32}')
    print(f'{route}: HTTP {status} code={code} request_id={rid}', file=sys.stderr)
    hints = {401:'Check existing token and IP allowlist.',403:'Check repository/endpoint permissions.',409:'Check offset and transfer identity.',413:'Check effective PHP/host size limits.',422:'Check file SHA-256 and repository/release metadata.',429:'Wait for Retry-After.',507:'Check storage quota and reservations.'}
    if status in hints: print(hints[status], file=sys.stderr)


class Transport:
    def __init__(self, base, token, folder):
        self.base = base
        self.token = token
        self.folder = pathlib.Path(folder)

    def call(self, route, fields=None, chunk=None):
        body, headers = self.folder/'body', self.folder/'headers'
        for attempt in range(4):
            body.unlink(missing_ok=True); headers.unlink(missing_ok=True)
            cmd = ['curl','--silent','--show-error','--connect-timeout','20','--max-time','180','--output',str(body),'--dump-header',str(headers),'--write-out','%{http_code}', '-H','Authorization: Bearer '+self.token,'-H','X-Upload-Token: '+self.token]
            url = self.base+'?api='+route
            if fields is None:
                url += '&'+urllib.parse.urlencode({'repository': os.environ.get('GITHUB_REPOSITORY','')})
            else:
                for k,v in fields.items(): cmd += ['--form-string', f'{k}={v}']
                if chunk is not None: cmd += ['-F', 'file=@'+str(chunk)]
            result=subprocess.run(cmd+[url],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
            try: status=int(result.stdout.strip())
            except ValueError: status=0
            try:
                data=json.loads(body.read_text());data=data if isinstance(data,dict) else {}
            except (OSError,ValueError,UnicodeError): data={}
            if result.returncode==0 and status not in (408,429,500,502,503,504):return status,data
            if attempt==3:return status,data
            delay=2**attempt
            if headers.exists():
                found=re.findall(r'^Retry-After:\s*(\d+)\s*$',headers.read_text(errors='replace'),re.M|re.I)
                if found: delay=min(120,max(delay,int(found[-1])))
            print(f'{route}: transient HTTP {status or "000"}; retrying same request in {delay}s',file=sys.stderr)
            time.sleep(delay)
        raise AssertionError('unreachable')


def verify(data, size, sha):
    a=data.get('artifact',{})
    if not isinstance(a,dict) or data.get('ok') is not True or a.get('size')!=size or a.get('sha256')!=sha or not re.fullmatch(r'[a-f0-9]{24}',str(a.get('id',''))):
        raise ClientError('Server did not confirm artifact ID, SHA-256 and size')
    print('Verified Serv00 upload receipt: '+json.dumps({'id':a['id'],'size':size,'sha256':sha,'duplicate':bool(data.get('duplicate'))}))


def main():
    ap=argparse.ArgumentParser();ap.add_argument('file',type=pathlib.Path);ap.add_argument('--if-needed',action='store_true',help='Only upload when effective PHP direct limits require chunks');args=ap.parse_args()
    f=args.file; size=f.stat().st_size
    if size<1:raise ClientError('Cannot upload empty file')
    token=os.environ.get('SERV00_UPLOAD_TOKEN','')
    if not token:raise ClientError('Missing SERV00_UPLOAD_TOKEN')
    with tempfile.TemporaryDirectory(prefix='buildhub-chunk-') as tmp:
        t=Transport(endpoint(),token,tmp)
        # upload-check is read-only and available in repair 4.5.1+; older versions fall back to direct.
        status,probe=t.call('upload-check')
        if status in (401,404,405) and probe.get('code') not in ('ci_auth_rejected','ci_ip_denied') and probe.get('error') not in ('Unauthorized',):
            return 4
        if status!=200 or probe.get('ok') is not True:
            diagnose('upload-check',status,probe);return 22
        if size>int(probe.get('application_max_bytes',0)):
            raise ClientError('File exceeds full-file application limit')
        limits=[int(probe.get('upload_max_bytes',0)),int(probe.get('post_max_bytes',0))]
        if args.if_needed and probe.get('file_uploads') is True and probe.get('temp_writable') is True and limits[0]>=size and (limits[1]==0 or limits[1]>=size+65536):return 3
        status,check=t.call('upload-chunk-check')
        if status in (401,404,405) and check.get('code') not in ('ci_auth_rejected','ci_ip_denied') and check.get('error')!='Unauthorized':return 4
        if status!=200 or check.get('ok') is not True or check.get('chunk_upload_protocol')!=1:
            diagnose('upload-chunk-check',status,check);return 22
        if check.get('file_uploads') is not True or check.get('temp_writable') is not True:raise ClientError('Web PHP uploads or temporary storage unavailable')
        limit=min(4*1024*1024,int(check.get('chunk_max_bytes',0)))
        if limit<256*1024:raise ClientError('Effective chunk limit below 256 KiB; check hosting PHP settings')
        if size>int(check.get('application_max_bytes',0)):raise ClientError('File exceeds full-file application limit')
        sha=digest(f)
        # PHP safeFilename convention. Do not silently change the original release name:
        # fail clearly for names the chunk protocol cannot preserve.
        name=f.name
        if not name or len(name.encode('utf-8'))>180 or name.strip('.-')!=name or any(not(c.isalnum() or c in '._()+-') for c in name):raise ClientError('File basename not supported by chunk protocol; use a safe basename')
        fields={'repository':os.environ.get('GITHUB_REPOSITORY',''),'name':name,'sha256':sha,'size':str(size)}
        for key,env in [('branch','GITHUB_REF_NAME'),('commit','GITHUB_SHA'),('run_id','GITHUB_RUN_ID'),('run_attempt','GITHUB_RUN_ATTEMPT'),('workflow','GITHUB_WORKFLOW'),('job','GITHUB_JOB'),('tag','BH_TAG'),('run_number','GITHUB_RUN_NUMBER')]:fields[key]=os.environ.get(env,'')
        fields['source']=os.environ.get('BH_SOURCE','github-actions')
        if os.environ.get('RECEIPT_SUPPORTED')=='true':fields['notify']='receipt'
        if not fields['repository']:raise ClientError('Chunk uploads require repository identity')
        print(f'BuildHub chunk protocol 1: {size} bytes, chunk limit {limit}, SHA-256 {sha}')
        offset=0; chunk=pathlib.Path(tmp)/'chunk.bin'; conflicts=0
        with f.open('rb') as stream:
            while offset<size:
                stream.seek(offset);data=stream.read(min(limit,size-offset))
                if not data:raise ClientError('Local file changed during upload')
                chunk.write_bytes(data)
                status,r=t.call('upload-chunk',dict(fields,action='append',offset=str(offset),chunk_sha256=hashlib.sha256(data).hexdigest()),chunk)
                if status in (200,201) and r.get('artifact'):
                    verify(r,size,sha);return 0
                if status==413 and limit>256*1024 and r.get('code') not in ('application_file_limit','storage_capacity'):
                    limit=max(256*1024,limit//2);print(f'Reducing chunk size to {limit} bytes');continue
                if status==409 and r.get('code') in ('offset_conflict','stage_missing') and type(r.get('offset')) is int and 0<=r['offset']<=size and conflicts<4:
                    offset=r['offset'];conflicts+=1;continue
                if status!=200 or r.get('ok') is not True or r.get('sha256')!=sha or r.get('size')!=size or type(r.get('offset')) is not int or not offset+len(data)<=r['offset']<=size:
                    diagnose('upload-chunk append',status,r);return 22
                offset=r['offset'];conflicts=0;print(f'Chunk acknowledged: {offset}/{size}')
        status,r=t.call('upload-chunk',dict(fields,action='commit'))
        if status not in (200,201):diagnose('upload-chunk commit',status,r);return 22
        verify(r,size,sha);return 0


if __name__=='__main__':
    try:sys.exit(main())
    except (ClientError,ValueError,OSError,KeyError,TypeError) as e:
        # OSError/KeyError can expose local paths or environment names; no raw exception dump.
        print('Chunk publication failed: '+(str(e) if isinstance(e,ClientError) else type(e).__name__),file=sys.stderr);sys.exit(22)
