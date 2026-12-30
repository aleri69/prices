"""One validated snapshot, independent compare-and-swap writes. Never fetch prices here."""
import json, os, subprocess, sys, tempfile, time, hashlib, math, re, copy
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

# Live-use threshold is unchanged. Publication can also carry a newer,
# correctly labelled historical quote after the market closes. The two
# thresholds must not be conflated with generation time or trade time.
LIVE_AGE = timedelta(minutes=30)
HISTORICAL_AGE = timedelta(hours=72)
IRAN = timezone(timedelta(hours=3, minutes=30))


def observation(row, generated):
    """Return (exact timestamp or None, Tehran calendar date or None).

    Day-only evidence is never converted to midnight/a synthetic trade clock.
    """
    src = row.get('source', {})
    clock = stamp(src['observed_at']) if src.get('observed_at') else None
    day = datetime.fromisoformat(src['observed_on']).date() if src.get('observed_on') else None
    if clock and clock > generated:
        raise ValueError('Future observation')
    if day and day > generated.astimezone(IRAN).date():
        raise ValueError('Future observation day')
    if clock:
        clock_day = clock.astimezone(IRAN).date()
        if day and day != clock_day:
            raise ValueError('Inconsistent observation day and clock')
        day = clock_day
    return clock, day


def core_status(row, generated):
    clock, day = observation(row, generated)
    quality = row.get('source', {}).get('observation_quality')
    if quality == 'frozen':
        raise ValueError('Frozen core observation')
    if clock is not None:
        age = generated - clock
        if age > HISTORICAL_AGE:
            raise ValueError('Obsolete core observation exceeds 72 hours')
        if age > LIVE_AGE and quality != 'old':
            raise ValueError('Stale core observation not flagged old')
        if quality not in {'old', 'clock_label'}:
            raise ValueError('Unsupported core clock quality')
        return 'historical_clock' if quality == 'old' else 'recent_clock'
    if day is None:
        raise ValueError('Missing core observation date and clock')
    days = (generated.astimezone(IRAN).date() - day).days
    # With only a calendar date, the oldest possible time is unknown.
    # Accept today and the previous two calendar days, never as live.
    if days > 2:
        raise ValueError('Obsolete core observation day exceeds two calendar days')
    if quality not in ({'old'} if days else {'day_only', 'old'}):
        raise ValueError('Day-only core observation not flagged correctly')
    return 'historical_day'


def validate_candidate(d, previous=None):
    r=rows(d); gen=stamp(d['generated_at'])
    if not CORE <= r.keys(): raise ValueError('Missing core markets: '+', '.join(sorted(CORE-r.keys())))
    # Report the precise failing market (stable order). No missing clock is
    # silently filled with generated_at; day-only evidence remains day-only.
    for k in sorted(CORE):
        try: core_status(r[k], gen)
        except (ValueError, TypeError, KeyError) as exc:
            raise ValueError(f'{k}: {exc}') from None
    if previous is not None:
        old=rows(previous); old_gen=stamp(previous['generated_at'])
        if not old.keys()<=r.keys(): raise ValueError('Candidate drops existing markets')
        if gen<=old_gen: raise ValueError('Non-new snapshot')
        advances = any(observation(r[k], gen)[1] is not None for k in r.keys()-old.keys())
        for k in sorted(old):
            prior, prior_day=observation(old[k],old_gen)
            current, current_day=observation(r[k],gen)
            if prior_day and (not current_day or current_day<prior_day):
                raise ValueError('Observation regression: '+k)
            if prior and current and current<prior:
                raise ValueError('Observation regression: '+k)
            if prior and not current and current_day==prior_day:
                raise ValueError('Observation precision regression: '+k)
            same_clock = prior is not None and current == prior
            same_day_only = prior is None and current is None and prior_day is not None and current_day == prior_day
            if (same_clock or same_day_only) and r[k]['current']!=old[k]['current']:
                raise ValueError('Conflicting price at same observation: '+k)
            label=old[k].get('source',{}).get('observed_label')
            if (k in CORE and prior and current and label and re.fullmatch(r'[\d:]+', label.strip())
                and label==r[k]['source'].get('observed_label') and r[k]['current']==old[k]['current']
                and current>prior):
                raise ValueError('Repeated undated clock cannot prove newer observation: '+k)
            if (current_day and (not prior_day or current_day>prior_day)) or (current and prior and current>prior):
                advances=True
            if current and not prior and current_day==prior_day:
                advances=True # genuinely more precise source evidence
        if not advances:
            raise ValueError('No newer observation; retain previous snapshot')


def reconcile_precision(d, history, priors):
    """Carry complete previously observed rows, never attach old clocks to new amounts.

    Only same-day loss of precision / ambiguous same-day values are repaired.
    Other regressions remain subject to the publication guard. No fresh sample
    or price-change timestamp is added for a carried row.
    """
    d, history = copy.deepcopy(d), copy.deepcopy(history)
    gen = stamp(d['generated_at']); carried = {}
    for repo, previous, previous_history in sorted(priors, key=lambda p: stamp(p[1]['generated_at'])):
        old_gen = stamp(previous['generated_at'])
        if old_gen >= gen: raise ValueError('Previous snapshot is not older than candidate')
        old = rows(previous)
        for group in ('gold','currency','crypto'):
            for key, row in list(d['data'][group].items()):
                if key not in old: continue
                before, day = observation(old[key], old_gen)
                after, new_day = observation(row, gen)
                if day is None or day != new_day: continue
                ambiguous = after is None and (before is not None or row['current'] != old[key]['current'])
                # A second destination can have a later precise observation.
                if not ambiguous and key in carried and before and after and before > after:
                    ambiguous = True
                if not ambiguous: continue
                saved = copy.deepcopy(old[key]); src = saved['source']
                if src.get('observation_quality') not in {'frozen','old'}:
                    src['observation_quality'] = 'old' if (before and gen-before > LIVE_AGE) or day < gen.astimezone(IRAN).date() else ('clock_label' if before else 'day_only')
                # Exact observed_at, label, raw amount and rolling range are kept.
                d['data'][group][key] = saved
                carried[key] = {'repository':repo,'reason':'same-day imprecise or ambiguous observation', 'observed_at':src.get('observed_at'), 'observed_on':day.isoformat()}
                for field in ('samples','last_changes'):
                    target = history.setdefault(field,{})
                    evidence = previous_history.get(field,{}).get(key)
                    if evidence is None: target.pop(key,None)
                    else: target[key] = copy.deepcopy(evidence)
    if carried:
        source=d['source']; rr=rows(d)
        source['old_markets']=sorted(k for k,v in rr.items() if v['source'].get('observation_quality')=='old')
        source['frozen_markets']=sorted(k for k,v in rr.items() if v['source'].get('observation_quality')=='frozen')
        source['observation_quality']='degraded' if source['old_markets'] or source['frozen_markets'] or source.get('missing_core_markets') or source.get('missing_domestic_markets') or len(rr)<12 else 'sampled'
        source['carried_observations']=carried
    return d, history, carried


def restored_priors():
    path=Path('build/restore-snapshots.json')
    if not path.exists(): return []  # local unit harness; workflow requires restore
    priors=[]
    for repo, entry in json.loads(path.read_text()).items():
        if repo not in REPOS: raise ValueError('Unknown restore repository')
        validate_history(entry['feed'],json.dumps(entry['history']))
        priors.append((repo,entry['feed'],entry['history']))
    if not priors: raise ValueError('No valid restored snapshot')
    return priors


def validation_report(d):
    """Safe per-market diagnostics, written even when publication is refused."""
    generated=stamp(d['generated_at']); result={}
    for k in sorted(CORE):
        row=rows(d).get(k)
        if row is None:
            result[k]={'status':'rejected','reason':'missing market'}
            continue
        src=row.get('source',{}); entry={key:src.get(key) for key in ('provider','observed_label','observed_at','observed_on','observation_quality')}
        try:
            entry['status']=core_status(row,generated)
        except (ValueError,TypeError,KeyError) as exc:
            entry.update(status='rejected',reason=str(exc))
        try:
            clock,_=observation(row,generated)
            entry['age_minutes']=round((generated-clock).total_seconds()/60,2) if clock else None
        except (ValueError,TypeError,KeyError): entry['age_minutes']=None
        result[k]=entry
    return {'generated_at':d['generated_at'],'core':result,'live_threshold_minutes':30,'historical_limit_hours':72,'day_only_max_calendar_days':2}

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

def remote_tip(repo, token):
    """Read the live Git transport ref, not a cached REST or Raw response."""
    p=git('ls-remote','--exit-code','--heads',remote(repo),REF,token=token,check=False)
    if p.returncode==2: raise RuntimeError('market-data branch missing; refusing to reset')
    if p.returncode: raise RuntimeError('git ls-remote: '+git_error(p.stderr))
    lines=p.stdout.decode().splitlines()
    if len(lines)!=1: raise RuntimeError('Unexpected branch lookup result')
    fields=lines[0].split()
    if len(fields)!=2 or fields[1]!=REF or not re.fullmatch('[0-9a-f]{40}',fields[0]):
        raise ValueError('Invalid git branch tip')
    return fields[0]


def read_git_tip(repo,token):
    tip=remote_tip(repo,token)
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
    states=[]; report={}; priors={}; build=Path('build'); build.mkdir(exist_ok=True)
    snapshots=build/'restore-snapshots.json'; snapshots.unlink(missing_ok=True)
    output=build/'previous-history.json'
    output.unlink(missing_ok=True) # never reuse an unverified temporary result
    for repo in REPOS:
        try:
            tip,old,state=read_tip(repo,token)
            generated=validate_history(old,state)
            states.append((generated,repo,state))
            priors[repo]={'feed':old,'history':json.loads(state)}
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
    temp=snapshots.with_suffix('.tmp');temp.write_text(json.dumps(priors));temp.replace(snapshots)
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

def confirm_published(repo, token, commit):
    """Bounded read-only confirmation after a successful push.

    A matching Git commit ID binds the entire snapshot tree (feed, health,
    history). Do not issue another write if confirmation is delayed.
    """
    detail='no ref received'
    for attempt in range(3):
        try:
            actual=remote_tip(repo,token)
            if actual==commit: return True,'verified'
            detail='observed '+actual
        except (RuntimeError,ValueError) as e:
            detail=str(e)
        if attempt<2: time.sleep(2**attempt)
    return False,'Push acknowledged; remote tip not confirmed (expected '+commit+'; '+detail+')'


def publish_one(repo, token, commit, d):
    # Use authoritative Git reads for compare-and-swap writes. REST/Raw is
    # retained for public history restore, where caching is acceptable.
    for attempt in range(3):
        try:
            tip,old,_=read_git_tip(repo,token)
            if tip==commit: return True,'already confirmed'
            validate_candidate(d,old)
            git('push','--force-with-lease='+REF+':'+tip,remote(repo),commit+':'+REF,token=token)
        except ValueError as e: return False,str(e)
        except RuntimeError as e:
            # A transport failure can occur after the server commits. The
            # next iteration reads the live ref before considering a retry.
            if attempt==2:
                try:
                    if remote_tip(repo,token)==commit: return True,'already confirmed'
                except (RuntimeError,ValueError): pass
                return False,str(e)
            time.sleep(2**attempt)
            continue
        return confirm_published(repo,token,commit)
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
    d,h,s=[json.loads(Path('build',n).read_text()) for n in ('latest.json','health.json','history.json')]
    # Validate raw candidate before retaining any rows, and again after merge.
    subprocess.run([sys.executable,'scripts/validate_json.py','build/latest.json','--require-live'],check=True)
    validate_history(d,Path('build/history.json').read_bytes())
    priors=restored_priors()
    if os.environ.get('GITHUB_ACTIONS')=='true' and not priors: raise ValueError('Missing verified restore snapshots')
    d,s,carried=reconcile_precision(d,s,priors)
    if carried:
        for name,doc in [('latest.json',d),('history.json',s)]:
            Path('build',name).write_text(json.dumps(doc,ensure_ascii=False))
        h['carried_observations']=carried
        h['observation_quality']=d['source']['observation_quality']
        h['old_markets']=d['source']['old_markets'];h['frozen_markets']=d['source']['frozen_markets']
        Path('build/health.json').write_text(json.dumps(h,ensure_ascii=False))
        print('Retained prior observations: '+json.dumps(carried,ensure_ascii=False),flush=True)
    report=validation_report(d)
    report['carried_observations']=carried
    Path('build/validation-result.json').write_text(json.dumps(report,indent=2,ensure_ascii=False))
    for key,entry in report['core'].items():
        print(key,entry['status'],'age_minutes='+str(entry.get('age_minutes')),'observed_at='+str(entry.get('observed_at')),'observed_on='+str(entry.get('observed_on')),flush=True)
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'],'a') as out:
            print('Core observation policy: '+json.dumps(report,ensure_ascii=False),file=out)
    subprocess.run([sys.executable,'scripts/validate_json.py','build/latest.json','--require-live'],check=True)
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
