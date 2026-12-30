"""Offline regression tests for public restore and history preservation."""
import json, sys, subprocess
from pathlib import Path
from datetime import datetime,timezone
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import publish_mirrors as m


def snapshot(when='2026-12-23T18:26:32.977000+00:00'):
    old={'ok':True,'schema':'bahabar-market-v1','generated_at':when}
    ts=int(datetime.fromisoformat(when).timestamp()*1000)
    raw=json.dumps({'version':1,'updated_at':when,'samples':{'USD':[[ts,289500]]},'last_changes':{'USD':[ts,289500]}}).encode()
    return old,raw


def test_public_commit_pinned_read(monkeypatch):
    seen=[]; old,raw=snapshot(); sha='a'*40
    def fetch(url):
        seen.append(url)
        if 'api.github.com' in url:return json.dumps({'object':{'sha':sha}}).encode()
        if url.endswith('/data/latest.json'):return json.dumps(old).encode()
        return raw
    monkeypatch.setattr(m,'public_bytes',fetch)
    monkeypatch.setattr(m,'read_git_tip',lambda *_:pytest.fail('Public read should not use Git or token'))
    assert m.read_tip(m.REPOS[0],'invalid-token')==(sha,old,raw)
    assert all('/'+sha+'/' in u for u in seen[1:])


def test_anonymous_git_fallback(monkeypatch):
    old,raw=snapshot(); seen=[]
    def fail(*_):raise RuntimeError('Public read HTTP 429')
    def git(repo,token):seen.append(token);return 'a'*40,old,raw
    monkeypatch.setattr(m,'read_public_tip',fail);monkeypatch.setattr(m,'read_git_tip',git)
    assert m.read_tip(m.REPOS[0],'secret')[2]==raw
    assert seen==['']


def test_auth_only_after_public_failure(monkeypatch):
    old,raw=snapshot(); seen=[]
    def fail(*_):raise RuntimeError('Public read HTTP 404')
    def git(repo,token):
        seen.append(token)
        if not token:raise RuntimeError('repository inaccessible')
        return 'a'*40,old,raw
    monkeypatch.setattr(m,'read_public_tip',fail);monkeypatch.setattr(m,'read_git_tip',git)
    assert m.read_tip(m.REPOS[0],'secret')[2]==raw
    assert seen==['','secret']


def test_restore_chooses_latest_valid(monkeypatch,tmp_path):
    monkeypatch.chdir(tmp_path)
    old,raw=snapshot('2026-12-16T17:51:39.978000+00:00'); new,newraw=snapshot()
    monkeypatch.setattr(m,'read_tip',lambda repo,_:('a'*40,old,raw) if repo==m.REPOS[0] else ('b'*40,new,newraw))
    m.restore('')
    assert (tmp_path/'build/previous-history.json').read_bytes()==newraw
    assert json.loads((tmp_path/'build/restore-result.json').read_text())['selected']==m.REPOS[1]


def test_restore_rejects_corrupt_newer_state(monkeypatch,tmp_path):
    monkeypatch.chdir(tmp_path); old,raw=snapshot('2026-12-16T17:51:39.978000+00:00'); new,_=snapshot()
    monkeypatch.setattr(m,'read_tip',lambda repo,_:('a'*40,old,raw) if repo==m.REPOS[0] else ('b'*40,new,b'{"version":1,"samples":{}}'))
    m.restore('')
    assert (tmp_path/'build/previous-history.json').read_bytes()==raw


def test_restore_all_fail_closed(monkeypatch,tmp_path):
    monkeypatch.chdir(tmp_path); (tmp_path/'build').mkdir(); p=tmp_path/'build/previous-history.json';p.write_text('old temporary output')
    def fail(*_):raise RuntimeError('Public read HTTP 403; git ls-remote: authentication/permission')
    monkeypatch.setattr(m,'read_tip',fail)
    with pytest.raises(RuntimeError,match='refusing to reset'):m.restore('')
    assert not p.exists()
    report=json.loads((tmp_path/'build/restore-result.json').read_text());assert report['selected'] is None
    assert '403' in report[m.REPOS[0]]['reason']


def test_restore_rejects_mismatched_timestamp():
    old,_=snapshot(); _,raw=snapshot('2026-12-16T17:51:39.978000+00:00')
    with pytest.raises(ValueError,match='timestamps'):m.validate_history(old,raw)


def test_anonymous_git_clears_auth_and_safe_error(monkeypatch):
    def fake(args,**kwargs):
        env=kwargs['env'];assert env['GIT_CONFIG_VALUE_0']==env['GIT_CONFIG_VALUE_1']==''
        return subprocess.CompletedProcess(args,128,b'',b'Authentication failed for https://user:secret@github.com')
    monkeypatch.setattr(m.subprocess,'run',fake)
    with pytest.raises(RuntimeError,match='authentication/permission') as exc:m.git('fetch',token='')
    assert 'secret' not in str(exc.value)
