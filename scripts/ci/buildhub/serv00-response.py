#!/usr/bin/env python3
"""Parse trusted schema only; never print raw HTTP bodies or credentials."""
import hashlib,json,os,re,sys,urllib.parse
mode=sys.argv[1]
if mode=='endpoint':
    u=urllib.parse.urlsplit(os.environ['SERV00_UPLOAD_URL'].strip())
    if u.scheme!='https' or not u.hostname or u.username or u.password or u.fragment or u.query not in ('','api=upload'):sys.exit('Invalid SERV00_UPLOAD_URL: expected HTTPS endpoint, optionally ?api=upload')
    print(urllib.parse.urlunsplit((u.scheme,u.netloc,u.path,'','')));sys.exit(0)
if mode=='atleast':sys.exit(0 if tuple(map(int,sys.argv[2].split('.'))) >= tuple(map(int,sys.argv[3].split('.'))) else 1)
try:
    with open(sys.argv[2],encoding='utf-8') as f:r=json.load(f)
    if not isinstance(r,dict):raise ValueError()
except (OSError,ValueError,TypeError):
    if mode=='kind':print('non_json_response');sys.exit(0)
    if mode=='rid':print('unavailable');sys.exit(0)
    sys.exit('Server response was not a valid JSON object')
if mode=='kind':
    known={'ci_ip_denied','ci_auth_rejected','repository_invalid','php_post_limit','php_upload_limit','php_upload_missing','php_upload_partial','php_upload_tmp_write','php_upload_tmp_missing','application_file_limit','storage_capacity','rate_limited','storage_busy','chunk_body_limit','file_sha_mismatch_direct','upload_commit_failed'}
    code=r.get('code');e=r.get('error');print(code if isinstance(code,str) and code in known else {'Unauthorized':'ci_auth_rejected','Session expired':'dashboard_session_required','POST required':'post_required','Missing multipart file; check PHP post_max_size':'php_upload_missing','File exceeds PHP upload_max_filesize.':'php_upload_limit','Configuration incomplete':'server_not_configured','Too many requests. Try again later.':'rate_limited'}.get(e if isinstance(e,str) else '', 'other_json_response'))
elif mode=='rid':
    v=r.get('request_id','');t=os.environ.get('SERV00_UPLOAD_TOKEN','');print(v if isinstance(v,str) and re.fullmatch(r'[a-f0-9]{32}',v) and (not t or t not in v) else 'unavailable')
elif mode=='version':
    v=r.get('version','');
    if r.get('ok') is not True or r.get('configured') is not True or not isinstance(v,str) or not re.fullmatch(r'\d+\.\d+\.\d+',v):sys.exit('Status did not return a configured Build Hub JSON response')
    print(v)
elif mode=='upload':
    a=r.get('artifact',{});h=hashlib.sha256()
    with open(sys.argv[3],'rb') as f:
        for b in iter(lambda:f.read(1024*1024),b''):h.update(b)
    sha=h.hexdigest()
    if r.get('ok') is not True or not isinstance(a,dict) or a.get('sha256')!=sha or a.get('size')!=os.path.getsize(sys.argv[3]) or not re.fullmatch(r'[a-f0-9]{24}',str(a.get('id',''))):sys.exit('Upload response did not confirm artifact ID, size and SHA-256')
    print('Verified Serv00 upload receipt: '+json.dumps({'id':a['id'],'size':a['size'],'sha256':sha,'duplicate':bool(r.get('duplicate'))}))
elif mode=='receipt':
    a=r.get('receipt',{})
    if r.get('ok') is not True or not isinstance(a,dict) or not re.fullmatch(r'[a-f0-9]{24}',str(a.get('event_id',''))) or a.get('run_id')!=os.environ['GITHUB_RUN_ID'] or a.get('run_attempt')!=os.environ['GITHUB_RUN_ATTEMPT']:sys.exit('Build receipt response invalid')
    print('Confirmed CI receipt: '+json.dumps({k:a.get(k) for k in ('event_id','run_id','run_attempt','build_status','publish_status','file_count')}))
else:sys.exit('Unknown parser operation')
