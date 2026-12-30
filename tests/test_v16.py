"""Regression for Dec 28's GOLD18K close-time rejection. No live writes."""
import copy, json, sys, subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
import pytest
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
import publish_mirrors as m
import tgju_crawler as t
from source_adapters import TgjuAdapter

NOW=datetime(2026,12,28,18,25,55,tzinfo=timezone.utc)

def make(age=5):
    return {'generated_at':NOW.isoformat(),'data':{'currency':{k:{'current':100,'source':{'observed_at':(NOW-timedelta(minutes=age)).isoformat(),'observation_quality':'old' if age>30 else 'clock_label'}} for k in m.CORE},'gold':{},'crypto':{}}}

def gold(d): return d['data']['currency']['GOLD18K']

def test_evening_close_115_minutes_historical():
    d=make(115); old=make(5);old['generated_at']=(NOW-timedelta(days=1)).isoformat()
    for r in m.rows(old).values():r['source']['observed_at']=(NOW-timedelta(days=1,minutes=5)).isoformat()
    before=copy.deepcopy(d)
    m.validate_candidate(d,old)
    assert d==before
    assert m.validation_report(d)['core']['GOLD18K']['status']=='historical_clock'
    assert m.validation_report(d)['core']['GOLD18K']['age_minutes']==115

@pytest.mark.parametrize('age',[30,31,72*60])
def test_exact_boundaries(age):m.validate_candidate(make(age))

def test_reject_older_than_limit():
    with pytest.raises(ValueError,match='72 hours'):m.validate_candidate(make(72*60+1))

def test_future_and_unknown_never_accepted():
    d=make(-1)
    with pytest.raises(ValueError,match='Future'):m.validate_candidate(d)
    d=make();gold(d)['source']={'observation_quality':'sample_time_only'}
    with pytest.raises(ValueError,match='Missing core observation'):m.validate_candidate(d)

def test_old_mislabeled_as_live_rejected():
    d=make(115);gold(d)['source']['observation_quality']='clock_label'
    with pytest.raises(ValueError,match='not flagged old'):m.validate_candidate(d)

def test_day_only_is_never_fabricated():
    d=make();gold(d)['source']={'observed_on':'2026-12-27','observed_at':None,'observation_quality':'old'}
    m.validate_candidate(d)
    entry=m.validation_report(d)['core']['GOLD18K']
    assert entry['status']=='historical_day' and entry['age_minutes'] is None
    assert gold(d)['source']['observed_at'] is None
    gold(d)['source']['observed_on']='2026-12-25'
    with pytest.raises(ValueError,match='Obsolete'):m.validate_candidate(d)

def test_date_only_regression_blocks_write():
    d=make();old=copy.deepcopy(d);old['generated_at']=(NOW-timedelta(minutes=1)).isoformat()
    gold(d)['source']={'observed_on':'2026-12-27','observation_quality':'old'}
    with pytest.raises(ValueError,match='regression'):m.validate_candidate(d,old)

def test_previous_day_only_regression():
    d=make();old=copy.deepcopy(d);old['generated_at']=(NOW-timedelta(days=1)).isoformat()
    for r in m.rows(old).values():r['source']={'observed_on':'2026-12-27','observation_quality':'day_only'}
    gold(d)['source']={'observed_on':'2026-12-26','observation_quality':'old'}
    with pytest.raises(ValueError,match='regression'):m.validate_candidate(d,old)

def test_same_day_only_conflict():
    d=make();old=copy.deepcopy(d);old['generated_at']=(NOW-timedelta(minutes=1)).isoformat()
    for x in (gold(d),gold(old)):x['source']={'observed_on':'2026-12-28','observation_quality':'day_only'}
    gold(d)['current']=101
    with pytest.raises(ValueError,match='Conflicting price'):m.validate_candidate(d,old)

def test_no_advancement_does_not_replace_previous():
    d=make(115);old=copy.deepcopy(d);old['generated_at']=(NOW-timedelta(minutes=1)).isoformat()
    with pytest.raises(ValueError,match='No newer observation'):m.validate_candidate(d,old)

def test_repeated_undated_clock_not_retimestamped():
    d=make(115);old=copy.deepcopy(d);old['generated_at']=(NOW-timedelta(days=1)).isoformat()
    for r in m.rows(old).values():r['source']['observed_at']=(NOW-timedelta(days=1,minutes=115)).isoformat()
    for x in (gold(d),gold(old)):x['source']['observed_label']='۱۹:۵۹:۵۵'
    with pytest.raises(ValueError,match='Repeated undated'):m.validate_candidate(d,old)

def test_real_tgju_historical_day_only_fixture(tmp_path):
    # Actual November 12 stored page, with original Persian date-only labels.
    when=datetime(2026,11,12,18,25,tzinfo=timezone.utc)
    now=int(when.timestamp()*1000)
    quotes=TgjuAdapter().parse((ROOT/'tests/fixtures/tgju-20261112-visible-rows.html').read_text()).quotes
    state=t.update_state({'version':1,'samples':{}},quotes,now)
    d=t.build_payload(quotes,state,now,allow_partial=True)
    d['source']['input_mode']='fixture'
    assert d['market_count']==34
    m.validate_candidate(d)
    assert d['data']['gold']['GOLD18K']['source']['observed_on']=='2026-11-11'
    assert d['data']['gold']['GOLD18K']['source']['observed_at'] is None
    assert d['data']['gold']['OUNCE']['source']['observed_on']=='2026-11-11'
    assert d['data']['gold']['OUNCE']['source']['observed_at'] is None
    assert d['data']['gold']['OUNCE']['source']['observation_quality']=='old'
    path=tmp_path/'fixture.json';path.write_text(json.dumps(d))
    cmd=[sys.executable,str(ROOT/'scripts/validate_json.py'),str(path)]
    assert subprocess.run(cmd,capture_output=True).returncode==0
    assert subprocess.run(cmd+['--require-live'],capture_output=True).returncode!=0

def test_invalid_candidate_never_pushes(monkeypatch):
    d=make(73*60); old=make(5)
    monkeypatch.setattr(m,'read_git_tip',lambda *_:('a'*40,old,b''))
    monkeypatch.setattr(m,'git',lambda *a,**kw:pytest.fail('Invalid snapshot must not be pushed'))
    ok,reason=m.publish_one(m.REPOS[0],'secret','b'*40,d)
    assert not ok and 'Obsolete' in reason


def test_publish_main_with_historical_network_simulation(tmp_path,monkeypatch):
    # Explicitly simulated network document; never sent to a real destination.
    # Actual fixture amounts/units combined with synthetic current observation
    # clocks exercise the CLI validator and publish entry point together.
    now=int(datetime.now(timezone.utc).timestamp()*1000)
    at=(datetime.fromtimestamp(now/1000,timezone.utc)-timedelta(minutes=115)).isoformat()
    from dataclasses import replace
    actual=TgjuAdapter().parse((ROOT/'tests/fixtures/tgju-20261112-visible-rows.html').read_text()).quotes
    quotes={k:replace(q,observed_label=at) for k,q in actual.items()}
    state=t.update_state({'version':1,'samples':{}},quotes,now)
    d=t.build_payload(quotes,state,now,allow_partial=True)
    d['source']['input_mode']='network'  # simulation only, transport mocked below
    h={'ok':True,'generated_at':d['generated_at'],'market_count':d['market_count']}
    monkeypatch.chdir(tmp_path);(tmp_path/'scripts').mkdir();(tmp_path/'scripts/validate_json.py').symlink_to(ROOT/'scripts/validate_json.py');(tmp_path/'build').mkdir()
    for name,doc in [('latest.json',d),('health.json',h),('history.json',state)]:
        (tmp_path/'build'/name).write_text(json.dumps(doc))
    # Exercise the real runner contract: a prior feed and matching history are
    # mandatory even for this local integration simulation. Use an older
    # fixture-derived observation; never relax the production restore guard.
    earlier=now-24*60*60*1000
    earlier_at=(datetime.fromtimestamp(earlier/1000,timezone.utc)-timedelta(minutes=115)).isoformat()
    prior_quotes={k:replace(q,observed_label=earlier_at) for k,q in actual.items()}
    prior_state=t.update_state({'version':1,'samples':{}},prior_quotes,earlier)
    prior_feed=t.build_payload(prior_quotes,prior_state,earlier,allow_partial=True)
    (tmp_path/'build/restore-snapshots.json').write_text(json.dumps({'aleri69/prices':{'feed':prior_feed,'history':prior_state}}))
    monkeypatch.setenv('GITHUB_ACTIONS','true')
    monkeypatch.setenv('GITHUB_REPOSITORY','aleri69/prices');monkeypatch.setenv('GITHUB_TOKEN','dummy');monkeypatch.delenv('PRICES_MIRROR_TOKEN',raising=False)
    monkeypatch.setattr(sys,'argv',['publish_mirrors.py','publish']);monkeypatch.setattr(m,'make_commit',lambda _: 'a'*40)
    calls=[]
    def local_only(repo,token,commit,payload):
        calls.append(repo);assert payload==d;assert token=='dummy';return True,'simulated'
    monkeypatch.setattr(m,'publish_one',local_only)
    with pytest.raises(SystemExit) as exc:m.main()
    assert exc.value.code==1 # remote missing token is still an actual failure
    assert calls==['aleri69/prices']
    report=json.loads((tmp_path/'build/publish-result.json').read_text())
    assert report['destinations']['AASoftIR/prices'][0] is False
    assert report['destinations']['aleri69/prices'][0] is True
    assert json.loads((tmp_path/'build/validation-result.json').read_text())['core']['GOLD18K']['status']=='historical_clock'
    assert json.loads((tmp_path/'build/latest.json').read_text())==d
