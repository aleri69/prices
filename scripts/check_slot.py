"""One scheduled Tehran slot, no retry-triggered recrawls."""
import json, sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo


def slot_start(now):
    local=now.astimezone(ZoneInfo('Asia/Tehran'))
    for h in (9,21):
        start=local.replace(hour=h,minute=17,second=0,microsecond=0)
        if start<=local<start+timedelta(hours=1):
            return start
    return None


def allowed(now):
    return slot_start(now) is not None


def ensure_unpublished(now, restored):
    slot=slot_start(now)
    if slot is None:
        raise ValueError('Outside scheduled slot: no crawl and no catch-up')
    for repo in ('AASoftIR/prices','aleri69/prices'):
        result=restored.get(repo,{})
        if result.get('status')=='ok':
            previous=datetime.fromisoformat(result['generated_at'].replace('Z','+00:00'))
            if previous.tzinfo is None or previous>=slot:
                raise ValueError('Snapshot already exists for this slot (or later): '+repo+'; no recrawl')


if __name__=='__main__':
    now=datetime.now(ZoneInfo('UTC'))
    try:
        if len(sys.argv)==2:
            ensure_unpublished(now,json.loads(Path(sys.argv[1]).read_text()))
        elif not allowed(now):
            raise ValueError('Outside scheduled slot: no crawl and no catch-up')
    except ValueError as e:
        raise SystemExit(str(e)) from None
