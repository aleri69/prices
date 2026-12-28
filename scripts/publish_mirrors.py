"""One validated snapshot, independent compare-and-swap writes. Never fetch prices here."""
import json, os, subprocess, sys, tempfile, time, hashlib, math, re
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from http.client import HTTPException
from datetime import datetime, timezone, timedelta
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

REPOS = ('AASoftIR/prices', 'aleri69/prices')
CORE = {'USD','EUR','GOLD18K','SEKE_EMAMI','SEKE_NIM','SEKE_ROB'}
REF = 'refs/heads/market-data'
ROOT = Path(__file__).resolve().parents[1]

def stamp(s):
    d=datetime.fromisoformat(s.replace('Z','+00:00'))
    if d.tzinfo is None: raise ValueError('naive timestamp')
    return d

def rows(d):
    return {k:v for group in ('gold','currency','crypto') for k,v in d['data'][group].items()}

def validate_candidate(d, previous=None):
    r=rows(d); gen=stamp(d['generated_at'])
    if not CORE <= r.keys(): raise ValueError('Missing core markets')
    for k in CORE:
        obs=stamp(r[k]['source']['observed_at'])
        if not timedelta(0)<=gen-obs<=timedelta(minutes=30): raise ValueError('Missing/obsolete core observation: '+k)
        if r[k]['source'].get('observation_quality') in {'old','frozen'}: raise ValueError('Frozen core: '+k)
    if previous:
        old=rows(previous)
        if not old.keys()<=r.keys(): raise ValueError('Candidate drops existing markets')
        if gen<=stamp(previous['generated_at']): raise ValueError('Non-new snapshot')
        for k in old:
            prior=old.get(k,{}).get('source',{}).get('observed_at')
            if prior and (not r[k]['source'].get('observed_at') or stamp(r[k]['source']['observed_at'])<stamp(prior)): raise ValueError('Observation regression: '+k)
            if prior and stamp(r[k]['source']['observed_at'])==stamp(prior) and r[k]['current']!=old[k]['current']: raise ValueError('Conflicting price at same observation: '+k)
            label=old[k].get('source',{}).get('observed_label')
            if (k in CORE and prior and label and re.fullmatch(r'[\d:]+', label.strip())
                and label==r[k]['source'].get('observed_label') and r[k]['current']==old[k]['current']
                and stamp(r[k]['source']['observed_at'])>stamp(prior)):
                raise ValueError('Repeated undated clock cannot prove newer observation: '+k)

def git_error(stderr):
    """Classify without logging credentials, URLs, or arbitrary server output."""
    msg=stderr.decode(errors='replace').lower()
    for terms,label in [(('authentication failed','could not read username','401','403','permission denied','invalid username','invalid credentials'),'authentication/permission'),(('could not resolve','name resolution'),'DNS'),(('timed out','timeout'),'timeout'),(('ssl','certificate','tls'),'TLS'),(('stale info','non-fast-forward','fetch first'),'lease/conflict'),(('not a git repository',),'local checkout'),(('repository not found','404'),'repository inaccessible'),(('could not connect','failed to connect','connection reset'),'connection')]:
        if any(t in msg for t in terms): return label
    return 'unclassified git error'

def git(*args, token='', env=None, check=True):
    import base64
    # Explicitly clear inherited GitHub auth headers, even in checkout-created config.
    e={k:v for k,v in os.environ.items() if not k.startswith('GIT_CONFIG_')}
    e.update({'GIT_TERMINAL_PROMPT':'0','GIT_CONFIG_COUNT':'3',
              'GIT_CONFIG_KEY_0':'http.https://github.com/.extraheader','GIT_CONFIG_VALUE_0':'',
              'GIT_CONFIG_KEY_1':'http.https://github.com/.extraheader','GIT_CONFIG_VALUE_1':('AUTHORIZATION: basic '+base64.b64encode(('x-access-token:'+token).encode()).decode()) if token else '',
              'GIT_CONFIG_KEY_2':'credential.helper','GIT_CONFIG_VALUE_2':'',**(env or {})})
    try: p=subprocess.run(['git',*args],env=e,capture_output=True,timeout=45)
    except subprocess.TimeoutExpired: raise RuntimeError('git '+args[0]+': timeout') from None
    if check and p.returncode: raise RuntimeError('git '+args[0]+': '+git_error(p.stderr)+' (exit '+str(p.returncode)+')')
    return p

def remote(repo): return 'https://github.com/'+repo+'.git'

def public_bytes(url):
    try:
        with urlopen(Request(url,headers={'User-Agent':'BahaBar-Prices','Accept':'application/vnd.github+json'}),timeout=25) as r:
            data=r.read(8*1024*1024+1)
            if len(data)>8*1024*1024: raise RuntimeError('Public response exceeds 8 MiB')
            return data
    except HTTPError as e: raise RuntimeError('Public read HTTP '+str(e.code)) from None
    except (URLError,TimeoutError,OSError,HTTPException): raise RuntimeError('Public read network/DNS/TLS/timeout') from None

def read_public_tip(repo):
    # Resolve one immutable commit; reading a moving branch twice could mix snapshots.
    tip=json.loads(public_bytes('https://api.github.com/repos/'+repo+'/git/ref/heads/market-data'))['object']['sha']
    if not re.fullmatch('[0-9a-f]{40}',tip): raise ValueError('Invalid public branch tip')
    base='https://raw.githubusercontent.com/'+repo+'/'+tip+'/'
    old=json.loads(public_bytes(base+'data/latest.json'))
    state=public_bytes(base+'state/history.json')
    return tip,old,state

def read_git_tip(repo,token):
    p=git('ls-remote','--exit-code','--heads',remote(repo),REF,token=token,check=False)
    # Both configured branches already exist. Never infer an empty destination
    # from a failed or inaccessible branch lookup.
    if p.returncode==2: raise RuntimeError('market-data branch missing; refusing to reset')
    if p.returncode: raise RuntimeError('git ls-remote: '+git_error(p.stderr))
    tip=p.stdout.decode().split()[0]
    if not re.fullmatch('[0-9a-f]{40}',tip): raise ValueError('Invalid git branch tip')
    git('fetch','--no-tags',remote(repo),REF,token=token)
    # Reject a moving branch rather than mix two revisions.
    fetched=git('rev-parse','FETCH_HEAD',token='').stdout.decode().strip()
    if fetched!=tip: raise RuntimeError('Remote branch changed during read')
    old=git('show',tip+':data/latest.json',token='')
    state=git('show',tip+':state/history.json',token='')
    return tip,json.loads(old.stdout),state.stdout

def read_tip(repo, token=''):
    failures=[]
    # Public repositories do not require a PAT for reading. The optional
    # authenticated fallback also supports a later change to private visibility.
    for label,read in [('public HTTPS',lambda:read_public_tip(repo)),('anonymous git',lambda:read_git_tip(repo,''))]+([('authenticated git',lambda:read_git_tip(repo,token))] if token else []):
        try: return read()
        except (RuntimeError,ValueError,KeyError,TypeError,IndexError) as e:
            # Only our own safe errors, never a remote response body.
            detail=str(e) if isinstance(e,RuntimeError) else type(e).__name__
            failures.append(label+': '+detail)
    raise RuntimeError('; '.join(failures))

def validate_history(old, raw):
    if not isinstance(old,dict) or old.get('ok') is not True or old.get('schema')!='bahabar-market-v1':
        raise ValueError('Invalid previous feed envelope')
    generated=stamp(old['generated_at'])
    state=json.loads(raw)
    if not isinstance(state,dict) or state.get('version')!=1 or not isinstance(state.get('samples'),dict) or not state['samples']:
        raise ValueError('Invalid or empty rolling history')
    if stamp(state['updated_at'])!=generated: raise ValueError('History/feed timestamps do not match')
    upper=int(generated.timestamp()*1000)+1
    def valid(pair):
        return isinstance(pair,list) and len(pair)==2 and type(pair[0]) is int and 0<pair[0]<=upper and type(pair[1]) in (int,float) and math.isfinite(pair[1]) and pair[1]>0
    if not all(isinstance(series,list) and series and all(valid(pair) for pair in series) for series in state['samples'].values()):
        raise ValueError('Malformed history samples')
    changes=state.get('last_changes',{})
    if not isinstance(changes,dict) or not all(valid(pair) for pair in changes.values()): raise ValueError('Malformed last-change state')
    return generated

def restore(token=''):
    states=[]; report={}; build=Path('build'); build.mkdir(exist_ok=True)
    output=build/'previous-history.json'
    output.unlink(missing_ok=True) # never reuse an unverified temporary result
    for repo in REPOS:
        try:
            tip,old,state=read_tip(repo,token)
            generated=validate_history(old,state)
            states.append((generated,repo,state))
            report[repo]={'status':'ok','commit':tip,'generated_at':generated.isoformat(),'series':len(json.loads(state)['samples'])}
        except (RuntimeError,ValueError,KeyError,TypeError,OverflowError) as e:
            detail=str(e) if isinstance(e,RuntimeError) else 'Invalid history: '+type(e).__name__
            report[repo]={'status':'failed','reason':detail}
            print(repo,'restore failed:',detail,flush=True)
    selected=max(states,key=lambda x:x[0]) if states else None
    report['selected']=selected[1] if selected else None
    (build/'restore-result.json').write_text(json.dumps(report,indent=2))
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'],'a') as f: print('Restore: '+json.dumps(report),file=f)
    if not selected: raise RuntimeError('No previous history could be restored; refusing to reset rolling state')
    temp=output.with_suffix('.tmp');temp.write_bytes(selected[2]);temp.replace(output)
    print('Restored',selected[1],selected[0].isoformat(),flush=True)

def make_commit(token):
    with tempfile.TemporaryDirectory() as temp:
        e={'GIT_INDEX_FILE':temp+'/index','GIT_AUTHOR_NAME':'github-actions[bot]','GIT_COMMITTER_NAME':'github-actions[bot]','GIT_AUTHOR_EMAIL':'41898282+github-actions[bot]@users.noreply.github.com','GIT_COMMITTER_EMAIL':'41898282+github-actions[bot]@users.noreply.github.com'}
        git('read-tree','--empty',token=token,env=e)
        readme=Path(temp)/'README.md'
        readme.write_text('# BahaBar market data\n\nSame validated snapshot from the aleri69 writer. Observation clocks are per row.\n')
        h=git('hash-object','-w',str(readme),token=token).stdout.decode().strip()
        git('update-index','--add','--cacheinfo','100644,'+h+',README.md',token=token,env=e)
        for src,dest in [('latest.json','data/latest.json'),('health.json','data/health.json'),('history.json','state/history.json')]:
            h=git('hash-object','-w','build/'+src,token=token).stdout.decode().strip()
            git('update-index','--add','--cacheinfo','100644,'+h+','+dest,token=token,env=e)
        tree=git('write-tree',token=token,env=e).stdout.decode().strip()
        return git('commit-tree',tree,'-m','data: refresh validated TGJU snapshot',token=token,env=e).stdout.decode().strip()

def publish_one(repo, token, commit, d):
    for attempt in range(3):
        try:
            tip,old,_=read_tip(repo,token)
            if tip==commit: return True,'already confirmed'
            validate_candidate(d,old)
            git('push','--force-with-lease='+REF+':'+tip,remote(repo),commit+':'+REF,token=token)
            actual,_,_=read_tip(repo,token)
            if actual==commit: return True,'verified'
            raise RuntimeError('Remote tip not confirmed')
        except ValueError as e: return False,str(e)
        except Exception as e:
            if attempt==2: return False,str(e) if isinstance(e,RuntimeError) else type(e).__name__
            time.sleep(2**attempt)
    return False,'retry exhausted'

def publish_destinations(commit,d,token,native):
    results={}
    for repo in REPOS:
        credential = token if repo.lower() != 'aleri69/prices' else (native or token)
        if not credential:
            results[repo] = (False, 'PRICES_MIRROR_TOKEN missing (cross-repository Contents: write)' if repo != 'aleri69/prices' else 'GITHUB_TOKEN missing')
            continue
        results[repo] = publish_one(repo,credential,commit,d)
    return results

def main():
    if os.environ.get('GITHUB_REPOSITORY','').lower()!='aleri69/prices': raise SystemExit('Only aleri69/prices is the scheduled writer')
    token=os.environ.get('PRICES_MIRROR_TOKEN','').strip()
    if sys.argv[1]=='restore': restore(token); return
    subprocess.run([sys.executable,'scripts/validate_json.py','build/latest.json','--require-live'],check=True)
    d,h,s=[json.loads(Path('build',n).read_text()) for n in ('latest.json','health.json','history.json')]
    validate_candidate(d)
    validate_history(d,Path('build/history.json').read_bytes())
    if h['ok'] is not True or h['generated_at']!=d['generated_at'] or h['market_count']!=d['market_count'] or s['updated_at']!=d['generated_at'] or not s['samples']: raise ValueError('Inconsistent snapshot files')
    native=os.environ.get('GITHUB_TOKEN','').strip()
    commit=make_commit('')
    # Sequential git operations avoid competing writes to the shared FETCH_HEAD.
    results=publish_destinations(commit,d,token,native)
    report={'snapshot_sha256':hashlib.sha256(Path('build/latest.json').read_bytes()).hexdigest(),'commit':commit,'destinations':results}
    Path('build/publish-result.json').write_text(json.dumps(report,indent=2))
    print(json.dumps(report))
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'],'a') as out: print('Publication: '+json.dumps(report),file=out)
    if not all(v[0] for v in results.values()): raise SystemExit(1)
if __name__=='__main__': main()
