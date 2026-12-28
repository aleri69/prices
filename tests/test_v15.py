import sys
from pathlib import Path
from datetime import datetime,timezone
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import publish_mirrors as p
import tgju_crawler as t
from source_adapters import Batch,merge_batches

def test_missing_cross_repo_token_does_not_block_own(monkeypatch):
    calls=[]
    monkeypatch.setattr(p,'publish_one',lambda repo,token,c,d:(calls.append((repo,token)) or (True,'verified')))
    result=p.publish_destinations('commit',{},'','native')
    assert not result[p.REPOS[0]][0] and result[p.REPOS[1]][0]
    assert calls==[(p.REPOS[1],'native')]

def test_both_attempt_even_when_first_fails(monkeypatch):
    calls=[]
    def fake(repo,token,*_):
        calls.append((repo,token));return (repo==p.REPOS[1],'result')
    monkeypatch.setattr(p,'publish_one',fake)
    result=p.publish_destinations('commit',{},'mirror','native')
    assert calls==[(p.REPOS[0],'mirror'),(p.REPOS[1],'native')]
    assert not result[p.REPOS[0]][0] and result[p.REPOS[1]][0]

def test_equal_clock_conflict_quarantined():
    clock='2026-12-27T17:00:00+00:00';now=int(datetime(2026,12,27,17,5,tzinfo=timezone.utc).timestamp()*1000)
    a=t.RawQuote(280000,2800000,'IRR','Dollar',clock,1.,'tgju.org')
    b=t.RawQuote(290000,290000,'TOMAN','Dollar',clock,1.,'altin.exchange')
    result,diag=merge_batches([Batch('tgju',{'USD':a}),Batch('altin',{'USD':b})],now)
    assert 'USD' not in result and 'conflicting' in diag['altin']['errors']['USD']

def test_slot_rejects_duplicate():
    from check_slot import ensure_unpublished
    import pytest
    now=datetime(2026,12,27,18,0,tzinfo=timezone.utc)
    ensure_unpublished(now,{'aleri69/prices':{'status':'ok','generated_at':'2026-12-27T05:50:00+00:00'}})
    with pytest.raises(ValueError,match='already exists'):
        ensure_unpublished(now,{'aleri69/prices':{'status':'ok','generated_at':'2026-12-27T17:55:00+00:00'}})

def test_fresher_usd_updates_derived_without_inventing_clock():
    clock='2026-12-27T17:00:00+00:00'; newer='2026-12-27T17:04:00+00:00';now=int(datetime(2026,12,27,17,5,tzinfo=timezone.utc).timestamp()*1000)
    a=t.RawQuote(280000,2800000,'IRR','Dollar',clock,1.,'tgju.org')
    b=t.RawQuote(290000,290000,'TOMAN','Dollar',newer,1.,'altin.exchange')
    gold=t.RawQuote(560000000,2000,'USD','Ounce',clock,1.,'tgju.org')
    result,_=merge_batches([Batch('tgju',{'USD':a,'OUNCE':gold}),Batch('altin',{'USD':b})],now)
    assert result['USD'].value==290000 and result['OUNCE'].value==580000000 and result['OUNCE'].observed_label==clock
