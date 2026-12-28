#!/usr/bin/env python3
"""Pure client regression: no production endpoint, no real token/network."""
import contextlib,hashlib,importlib.util,io,os,pathlib,sys,tempfile
from unittest.mock import patch
p=pathlib.Path(__file__).resolve().parent/'buildhub/chunk-upload.py'
spec=importlib.util.spec_from_file_location('chunk_client',p);m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
with tempfile.TemporaryDirectory() as td:
    f=pathlib.Path(td)/'build.apk';payload=b'0123456789'*100000;f.write_bytes(payload);sha=hashlib.sha256(payload).hexdigest();size=len(payload)
    env={'SERV00_UPLOAD_URL':'https://example.test/ci.php?api=upload','SERV00_UPLOAD_TOKEN':'test-secret-only','GITHUB_REPOSITORY':'aleri69/test','GITHUB_RUN_ID':'4','GITHUB_RUN_ATTEMPT':'1','GITHUB_SHA':'abc','GITHUB_JOB':'build','RECEIPT_SUPPORTED':'true'}
    probe={'ok':True,'upload_max_bytes':524288,'post_max_bytes':786432,'application_max_bytes':2097152,'file_uploads':True,'temp_writable':True};check={'ok':True,'chunk_upload_protocol':1,'chunk_max_bytes':524288,'application_max_bytes':2097152,'file_uploads':True,'temp_writable':True}
    def run(scenario,if_needed=False):
        data=bytearray();calls=[];first=True;log=io.StringIO()
        def fake(self,route,fields=None,chunk=None):
            nonlocal first
            calls.append(route)
            if route=='upload-check':
                if scenario=='legacy':return 401,{'error':'Session expired'}
                if scenario=='denied':return 401,{'code':'ci_auth_rejected'}
                if scenario=='direct':return 200,dict(probe,upload_max_bytes=2097152,post_max_bytes=2097152)
                return 200,probe
            if route=='upload-chunk-check':return 200,check
            assert fields['sha256']==sha and fields['size']==str(size) and fields['notify']=='receipt' and fields['repository']=='aleri69/test'
            if fields['action']=='append':
                if scenario=='capacity':return 507,{'code':'stage_capacity'}
                if scenario=='owner':return 422,{'code':'repository_invalid'}
                if scenario=='duplicate':return 200,{'ok':True,'duplicate':True,'artifact':{'id':'a'*24,'size':size,'sha256':sha}}
                if scenario=='shrink' and first:first=False;return 413,{'code':'chunk_size'}
                if scenario=='resume' and first:first=False;data.extend(payload[:700000]);return 409,{'code':'offset_conflict','offset':700000}
                assert int(fields['offset'])==len(data)
                b=chunk.read_bytes();assert hashlib.sha256(b).hexdigest()==fields['chunk_sha256'];data.extend(b)
                return 200,{'ok':True,'offset':len(data),'size':size,'sha256':sha}
            assert fields['action']=='commit' and bytes(data)==payload
            return 201,{'ok':True,'artifact':{'id':'b'*24,'size':size,'sha256':sha if scenario!='bad_receipt' else '0'*64}}
        with patch.dict(os.environ,env,clear=False),patch.object(m.Transport,'call',fake),patch.object(sys,'argv',[str(p),str(f)]+(['--if-needed'] if if_needed else [])),contextlib.redirect_stdout(log),contextlib.redirect_stderr(log):
            try:r=m.main()
            except m.ClientError:r=22
        assert env['SERV00_UPLOAD_TOKEN'] not in log.getvalue();return r,calls,log.getvalue()
    for case in ('large','shrink','resume','duplicate'):
        r,calls,log=run(case);assert r==0 and 'Verified Serv00 upload receipt' in log,(case,r,log)
    assert run('direct',True)[0]==3
    assert run('legacy',True)[0]==4
    for case in ('denied','capacity','owner','bad_receipt'):assert run(case)[0]==22,case
    assert 'Reducing chunk size' in run('shrink')[2]
print('PASS chunk client: direct preflight, legacy fallback, 413 adaptive sizing, resume offset, duplicate, bad receipt, 401/422/507 fail closed (mock)')
