"""Independent, fail-closed price adapters; no publishing or implicit timestamps."""
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit
from concurrent.futures import ThreadPoolExecutor
import re, math
from bs4 import BeautifulSoup
@dataclass
class Batch:
    name:str
    quotes:dict=field(default_factory=dict)
    errors:dict=field(default_factory=dict)
class TgjuAdapter:
    name='tgju.org'
    def parse(self,html):
        import tgju_crawler as t
        b=Batch(self.name);b.quotes=t.parse_homepage(html,b.errors);return b
LABELS={'us dollar':'USD','euro':'EUR','18k gold per gram':'GOLD18K','24k gold per gram':'GOLD24K','full coin (imami)':'SEKE_EMAMI','emami coin':'SEKE_EMAMI','half coin':'SEKE_NIM','quarter coin':'SEKE_ROB','bahar azadi coin':'SEKE_BAHAR','gram sekke':'SEKE_1G'}
MONTHS='January February March April May June July August September October November December'.split()
def explicit_time(text):
    months='|'.join(MONTHS)
    m=re.search(r'(\d{1,2}):(\d{2})\s+\w+\s+(\d{1,2})\s+('+months+r')\s+(\d{4})\s*\(Tehran time\)',text,re.I)
    if m:h,mi,d,month,y=m.groups()
    else:
        m=re.search(r'('+months+r')\s+(\d{1,2}),\s*(\d{4}),\s*(\d{1,2}):(\d{2})\s+Tehran time',text,re.I)
        if not m:return None
        month,d,y,h,mi=m.groups()
    try:return datetime(int(y),MONTHS.index(month.title())+1,int(d),int(h),int(mi),tzinfo=timezone(timedelta(hours=3,minutes=30))).astimezone(timezone.utc)
    except ValueError:return None
class EnglishTableAdapter:
    def __init__(self,name,unit,urls):self.name,self.unit,self.urls=name,unit,urls
    def parse(self,html,now_ms):
        import tgju_crawler as t
        soup=BeautifulSoup(html,'html.parser');b=Batch(self.name)
        for table in soup.find_all('table'):
            if t.hidden(table):continue
            head=table.find('tr')
            if not head:continue
            cols=[c.get_text(' ',strip=True).lower() for c in head.find_all(['th','td'],recursive=False)]
            if self.unit=='IRR':
                if 'price (irr)' in cols:index=cols.index('price (irr)')
                elif 'sell' in cols and 'cash · irr' in soup.get_text(' ',strip=True).lower():index=cols.index('sell')
                else:continue
            else:
                if 'toman' not in cols:continue
                index=cols.index('toman')
            for row in table.find_all('tr')[1:]:
                if t.hidden(row):continue
                cells=row.find_all(['td','th'],recursive=False)
                if len(cells)<=index:continue
                label=cells[0].get_text(' ',strip=True);lower=label.lower()
                key=next((v for k,v in LABELS.items() if lower==k or lower.startswith(k+' ') or lower==k+v.lower()),None)
                if not key or 'transfer' in lower or 'havaleh' in lower:continue
                at=explicit_time(label);raw=cells[index].get_text(' ',strip=True).replace(',','')
                if not at or at.timestamp()*1000>now_ms or not re.fullmatch(r'[0-9]+(?:\.[0-9]+)?',raw):b.errors[key]='missing row clock / invalid amount';continue
                n=float(raw)
                if not math.isfinite(n) or n<=0:continue
                q=t.RawQuote(n/10 if self.unit=='IRR' else n,n,self.unit,label,at.isoformat(),1.,self.name)
                if key in b.quotes and b.quotes[key]!=q:b.errors[key]='conflicting rows';b.quotes.pop(key,None);continue
                if b.errors.get(key)!='conflicting rows':b.quotes[key]=q
        return b
FALLBACKS=(EnglishTableAdapter('alanchand.com','IRR',('https://alanchand.com/en/currencies-price','https://alanchand.com/en/gold-price')),EnglishTableAdapter('altin.exchange','TOMAN',('https://altin.exchange/en/iran',)))
def fetch_page(url):
    import requests
    with requests.get(url,timeout=(5,12),stream=True,headers={'User-Agent':'BahaBar/6.0','Accept-Language':'en','Cache-Control':'no-cache'}) as r:
        r.raise_for_status();u=urlsplit(r.url)
        if u.scheme!='https' or u.hostname!=urlsplit(url).hostname:raise ValueError('unexpected redirect')
        data=bytearray()
        for chunk in r.iter_content(65536):
            data.extend(chunk)
            if len(data)>4_000_000:raise ValueError('oversized response')
        return data.decode('utf-8','strict')
def collect_fallbacks(now_ms,fetch=fetch_page):
    def run(a):
        result=Batch(a.name)
        for url in a.urls:
            try:
                b=a.parse(fetch(url),now_ms);result.quotes.update(b.quotes);result.errors.update(b.errors)
            except Exception as e:result.errors[url]=type(e).__name__
        return result
    with ThreadPoolExecutor(max_workers=2) as pool:return list(pool.map(run,FALLBACKS))
def merge_batches(batches,now_ms):
    import tgju_crawler as t
    result={};diagnostics={}; conflicts={}
    for batch in batches:
        diagnostics[batch.name]={'count':len(batch.quotes),'errors':dict(batch.errors)}
        for k,q in batch.quotes.items():
            at=t.observed_clock(q.observed_label,now_ms)
            if at and k in conflicts and at <= conflicts[k]:continue
            prev=result.get(k);old=t.observed_clock(prev.observed_label,now_ms) if prev else None
            if prev and at and old and at==old and not math.isclose(q.value,prev.value,rel_tol=1e-8):
                conflicts[k]=at;result.pop(k,None)
                diagnostics[batch.name]['errors'][k]='conflicting prices at same observation'
                continue
            if prev is None or (at and (not old or at>old)):result[k]=q
    # Derived USD-denominated assets use the selected validated USD rate.
    # build_payload preserves the earlier of the two observation timestamps.
    usd=result.get("USD")
    for k,q in list(result.items()):
        if q.source_unit != "USD": continue
        if usd is None:
            result.pop(k)
            diagnostics.setdefault("conversion", {"count":0,"errors":{}})["errors"][k]="USD unavailable or conflicting"
        else:
            result[k]=replace(q,value=q.source_value*usd.value*q.app_unit_multiplier)
    return result,diagnostics
