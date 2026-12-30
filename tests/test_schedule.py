"""Offline mirror publication and scheduling regressions."""
import copy, json, sys
from pathlib import Path
from datetime import datetime, timezone, timedelta
import pytest, yaml
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
import publish_mirrors as m
from check_slot import allowed

@pytest.mark.parametrize('hour,minute,ok',[(5,47,True),(17,47,True),(18,46,True),(6,47,False),(11,3,False),(5,46,False)])
def test_slot(hour,minute,ok):
    assert allowed(datetime(2026,12,19,hour,minute,tzinfo=timezone.utc))==ok

def test_schedule_and_no_duplicate_crawler():
    wf=yaml.load((ROOT/'.github/workflows/update-tgju-prices.yml').read_text(),Loader=yaml.BaseLoader)
    assert wf['on']=={'schedule':[{'cron':'17 9,21 * * *','timezone':'Asia/Tehran'}]}
    assert 'aleri69/prices' in wf['jobs']['crawl']['if']
    assert sum(p.read_text().count('python scripts/tgju_crawler.py') for p in (ROOT/'.github/workflows').glob('*.yml'))==1
    assert all('upload-artifact' not in p.read_text() for p in (ROOT/'.github/workflows').glob('*.yml'))

@pytest.fixture
def snapshot():
    t=datetime(2026,12,19,18,tzinfo=timezone.utc)
    return {'generated_at':t.isoformat(),'data':{'currency':{k:{'current':1,'source':{'observed_at':(t-timedelta(minutes=5)).isoformat(),'observation_quality':'clock_label'}} for k in m.CORE},'gold':{},'crypto':{}}}

def test_coverage(snapshot):
    m.validate_candidate(snapshot)
    del snapshot['data']['currency']['USD']
    with pytest.raises(ValueError,match='Missing core'):m.validate_candidate(snapshot)

def test_regression(snapshot):
    old=copy.deepcopy(snapshot);old['generated_at']='2026-12-19T17:59:00+00:00'
    snapshot['data']['currency']['EUR']['source']['observed_at']='2026-12-19T17:45:00+00:00'
    with pytest.raises(ValueError,match='regression'):m.validate_candidate(snapshot,old)

def test_retries_and_lease(monkeypatch,snapshot):
    calls=[];tips=iter([('old',None,None),('old',None,None)])
    monkeypatch.setattr(m,'read_git_tip',lambda *a:next(tips))
    monkeypatch.setattr(m,'remote_tip',lambda *a:'new')
    monkeypatch.setattr(m.time,'sleep',lambda _:None)
    def fake(*args,**kwargs):
        calls.append(args)
        if len(calls)==1:raise RuntimeError('transient')
    monkeypatch.setattr(m,'git',fake)
    assert m.publish_one(m.REPOS[0],'secret','new',snapshot)==(True,'verified')
    assert len(calls)==2 and all('--force-with-lease=refs/heads/market-data:old' in x for x in calls)

def test_dropped_optional_market(snapshot):
    old=copy.deepcopy(snapshot);old['generated_at']='2026-12-19T17:59:00+00:00';old['data']['crypto']['BTC']={}
    with pytest.raises(ValueError,match='drops existing'):m.validate_candidate(snapshot,old)


def test_same_clock_changed_value_is_rejected(snapshot):
    old=copy.deepcopy(snapshot);old['generated_at']='2026-12-19T17:59:00+00:00'
    snapshot['data']['currency']['EUR']['current']=2
    with pytest.raises(ValueError,match='Conflicting price'):m.validate_candidate(snapshot,old)

def test_commit_contains_exact_bytes(tmp_path,monkeypatch,snapshot):
    import subprocess
    monkeypatch.chdir(tmp_path)
    subprocess.run(['git','init','-q'],check=True)
    build=tmp_path/'build';build.mkdir()
    for name,doc in [('latest.json',snapshot),('health.json',{'ok':True}),('history.json',{'samples':{'USD':[]}})]:
        (build/name).write_text(json.dumps(doc))
    commit=m.make_commit('dummy-local-token')
    for src,dest in [('latest.json','data/latest.json'),('health.json','data/health.json'),('history.json','state/history.json')]:
        assert subprocess.check_output(['git','show',commit+':'+dest])==(build/src).read_bytes()
    assert subprocess.check_output(['git','rev-list','--count',commit]).strip()==b'1'
