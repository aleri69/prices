"""Remote-confirmation regressions. No external network writes."""
import copy, json, subprocess, sys
from pathlib import Path
from datetime import datetime, timezone, timedelta
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import publish_mirrors as m

OLD='a'*40
NEW='b'*40

def candidate():
    now=datetime(2026,12,30,18,22,tzinfo=timezone.utc)
    return {'generated_at':now.isoformat(),'data':{'gold':{},'crypto':{},'currency':{k:{'current':1,'source':{'observed_at':(now-timedelta(minutes=112)).isoformat(),'observation_quality':'old'}} for k in m.CORE}}}

def previous(d):
    p=copy.deepcopy(d);p['generated_at']='2026-12-29T18:22:00+00:00'
    for row in m.rows(p).values(): row['source']['observed_at']='2026-12-29T16:30:00+00:00'
    return p

@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(m.time,'sleep',lambda _:None)

def test_stale_rest_cannot_override_git_confirmation(monkeypatch):
    d=candidate(); writes=[]
    monkeypatch.setattr(m,'read_tip',lambda *a:pytest.fail('Must not read cached REST/Raw during publication'))
    monkeypatch.setattr(m,'read_git_tip',lambda *a:(OLD,previous(d),b''))
    monkeypatch.setattr(m,'git',lambda *a,**k:writes.append(a))
    tips=iter([OLD,OLD,NEW]);monkeypatch.setattr(m,'remote_tip',lambda *a:next(tips))
    assert m.publish_one(m.REPOS[1],'native',NEW,d)==(True,'verified')
    assert len(writes)==1

def test_acknowledged_but_unconfirmed_never_repush(monkeypatch):
    d=candidate();writes=[]
    monkeypatch.setattr(m,'read_git_tip',lambda *a:(OLD,previous(d),b''))
    monkeypatch.setattr(m,'git',lambda *a,**k:writes.append(a))
    monkeypatch.setattr(m,'remote_tip',lambda *a:OLD)
    ok,detail=m.publish_one(m.REPOS[1],'native',NEW,d)
    assert not ok and 'Push acknowledged' in detail and OLD in detail
    assert len(writes)==1

def test_push_disconnect_after_commit_is_idempotent(monkeypatch):
    d=candidate();tips=iter([(OLD,previous(d),b''),(NEW,d,b'')]);calls=[]
    monkeypatch.setattr(m,'read_git_tip',lambda *a:next(tips))
    def push(*a,**kw):
        calls.append(a);raise RuntimeError('connection reset')
    monkeypatch.setattr(m,'git',push)
    assert m.publish_one(m.REPOS[1],'native',NEW,d)==(True,'already confirmed')
    assert len(calls)==1

def test_actual_git_bare_remote_roundtrip(tmp_path,monkeypatch):
    # Local Git, real commits and force-with-lease; no remote credentials.
    remote=tmp_path/'remote.git';local=tmp_path/'local';local.mkdir()
    subprocess.run(['git','init','--bare','-q',str(remote)],check=True)
    monkeypatch.chdir(local);subprocess.run(['git','init','-q'],check=True)
    monkeypatch.setattr(m,'remote',lambda repo:str(remote))
    d=candidate(); p=previous(d);Path('build').mkdir()
    def pack(doc):
        for name,obj in [('latest.json',doc),('health.json',{'generated_at':doc['generated_at']}),('history.json',{'updated_at':doc['generated_at']})]:
            Path('build',name).write_text(json.dumps(obj))
        return m.make_commit('')
    old=pack(p);m.git('push',str(remote),old+':'+m.REF)
    new=pack(d)
    assert m.publish_one(m.REPOS[1],'',new,d)==(True,'verified')
    assert m.remote_tip(m.REPOS[1],'')==new
    for file, target in [('latest.json','data/latest.json'),('health.json','data/health.json'),('history.json','state/history.json')]:
        assert subprocess.check_output(['git','--git-dir='+str(remote),'show',new+':'+target])==Path('build',file).read_bytes()
    assert m.publish_one(m.REPOS[1],'',new,d)==(True,'already confirmed')

def test_remote_tip_rejects_wrong_ref(monkeypatch):
    monkeypatch.setattr(m,'git',lambda *a,**kw:subprocess.CompletedProcess([],0,(NEW+'\trefs/heads/main\n').encode(),b''))
    with pytest.raises(ValueError,match='Invalid git branch tip'):m.remote_tip(m.REPOS[1],'')
