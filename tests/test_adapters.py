from datetime import datetime,timezone,timedelta
from pathlib import Path
import sys,copy
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import tgju_crawler as t
from source_adapters import TgjuAdapter,FALLBACKS,merge_batches,Batch,collect_fallbacks
from publish_mirrors import validate_candidate,CORE
NOW=int(datetime(2026,12,23,17,tzinfo=timezone.utc).timestamp()*1000)
def test_real_tgju_fixture():
    p=Path(__file__).parent/'fixtures/tgju-20261112-visible-rows.html'
    b=TgjuAdapter().parse(p.read_text()); assert b.quotes['GOLD18K'].value==25178700
    assert len(b.quotes)>=30
    assert t.observed_clock(b.quotes['GOLD18K'].observed_label,NOW) is None
# Synthetic markup based on visible column contracts; NOT captured source HTML.
def table(head,label,value):
    return f'<table><tr><th>Name</th><th>{head}</th></tr><tr><td>{label}</td><td>{value}</td></tr></table>'
def test_altin_explicit_clock_and_toman():
    b=FALLBACKS[1].parse(table('Toman','US Dollar December 23, 2026, 20:00 Tehran time','290,090'),NOW)
    assert b.quotes['USD'].value==290090 and b.quotes['USD'].source_unit=='TOMAN'
    assert t.observed_clock(b.quotes['USD'].observed_label,NOW)==datetime(2026,12,23,16,30,tzinfo=timezone.utc)
def test_alan_irr_explicit_row_clock():
    b=FALLBACKS[0].parse(table('Price (IRR)','18K Gold per Gram 20:00 Wednesday 23 December 2026 (Tehran time)','248,511,000'),NOW)
    assert b.quotes['GOLD18K'].value==24851100
    assert not t.quarantine_prices(b.quotes,{})=={}
def test_no_fetch_time_as_trade_time():
    assert not FALLBACKS[0].parse(table('Price (IRR)','18K Gold per Gram','248,511,000'),NOW).quotes
    assert not FALLBACKS[1].parse(table('Toman','US Dollar Transfer December 23, 2026, 20:00 Tehran time','205,000'),NOW).quotes
    assert not FALLBACKS[1].parse(table('Toman','US Dollar December 24, 2026, 20:00 Tehran time','290,090'),NOW).quotes
def test_source_failure_isolated():
    def fetch(url):
        if 'alanchand' in url:raise TimeoutError()
        return table('Toman','US Dollar December 23, 2026, 20:00 Tehran time','290,090')
    b=collect_fallbacks(NOW,fetch);assert b[0].errors and b[1].quotes
    assert merge_batches(b,NOW)[0]['USD'].value==290090
def test_stale_guard_and_optional_regression():
    now=datetime.fromtimestamp(NOW/1000,timezone.utc)
    def row(at):return {'current':1,'source':{'observed_at':at.isoformat(),'observation_quality':'clock_label'}}
    d={'generated_at':now.isoformat(),'data':{'currency':{k:row(now-timedelta(minutes=10)) for k in CORE},'gold':{},'crypto':{'BTC':row(now-timedelta(minutes=10))}}}
    validate_candidate(d)
    old=copy.deepcopy(d);old['generated_at']=(now-timedelta(minutes=1)).isoformat();old['data']['crypto']['BTC']=row(now-timedelta(minutes=5))
    with pytest.raises(ValueError,match='regression'):validate_candidate(d,old)
    d['data']['currency']['USD']=row(now-timedelta(minutes=31))
    with pytest.raises(ValueError,match='not flagged old'):validate_candidate(d)
    d['data']['currency']['USD']['source']['observation_quality']='old'
    validate_candidate(d)
    d['data']['currency']['USD']=row(now-timedelta(hours=73))
    d['data']['currency']['USD']['source']['observation_quality']='old'
    with pytest.raises(ValueError,match='Obsolete'):validate_candidate(d)
