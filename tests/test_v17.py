import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import copy
from datetime import datetime, timedelta, timezone
import publish_mirrors as p
from test_v16 import make, NOW

def test_aed_precision_preserves_complete_row_and_history():
    prior=make(20); prior['generated_at']=(NOW-timedelta(minutes=10)).isoformat()
    d=make(5)
    prev={'current':80000,'source':{'raw_value':800000,'raw_unit':'IRR','observed_at':(NOW-timedelta(minutes=20)).isoformat(),'observation_quality':'clock_label'},'min':{'1hour':79000},'max':{'1hour':81000}}
    prior['data']['currency']['AED']=prev
    d['data']['currency']['AED']={'current':90000,'source':{'raw_value':900000,'raw_unit':'IRR','observed_on':'2026-12-28','observed_at':None,'observation_quality':'day_only'}}
    d['source']={}
    old_history={'samples':{'AED':[[123,80000]]},'last_changes':{'AED':[123,80000]}}
    new_history={'samples':{'AED':[[456,90000]]},'last_changes':{'AED':[456,90000]}}
    got,state,carried=p.reconcile_precision(d,new_history,[('aleri69/prices',prior,old_history)])
    assert got['data']['currency']['AED']==prev
    assert state==old_history and 'AED' in carried
    assert d['data']['currency']['AED']['current']==90000
    # Other markets really advance; strict per-destination validator still applies.
    p.validate_candidate(got,prior)

def test_new_day_never_inherits_clock():
    prior=make(24*60);prior['generated_at']=(NOW-timedelta(hours=23)).isoformat()
    d=make();d['source']={}
    prior['data']['currency']['AED']={'current':80,'source':{'observed_at':(NOW-timedelta(days=1)).isoformat(),'observation_quality':'old'}}
    d['data']['currency']['AED']={'current':81,'source':{'observed_on':'2026-12-28','observation_quality':'day_only'}}
    got,_,carried=p.reconcile_precision(d,{},[('aleri69/prices',prior,{})])
    assert not carried and got==d

def test_no_advancement_remains_rejected():
    prior=make(20);prior['generated_at']=(NOW-timedelta(minutes=10)).isoformat();d=copy.deepcopy(prior);d['generated_at']=NOW.isoformat();d['source']={}
    prior['data']['currency']['AED']={'current':80,'source':{'observed_at':(NOW-timedelta(minutes=20)).isoformat(),'observation_quality':'clock_label'}}
    d['data']['currency']['AED']={'current':81,'source':{'observed_on':'2026-12-28','observation_quality':'day_only'}}
    got,_,_=p.reconcile_precision(d,{},[('aleri69/prices',prior,{})])
    import pytest
    with pytest.raises(ValueError,match='No newer observation'):p.validate_candidate(got,prior)
