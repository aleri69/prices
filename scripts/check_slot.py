from datetime import datetime,timedelta
from zoneinfo import ZoneInfo

def allowed(now):
    local=now.astimezone(ZoneInfo('Asia/Tehran'))
    return any(local.replace(hour=h,minute=17,second=0,microsecond=0)<=local<local.replace(hour=h,minute=17,second=0,microsecond=0)+timedelta(hours=1) for h in (9,21))
if __name__=='__main__' and not allowed(datetime.now(ZoneInfo('UTC'))):
    raise SystemExit('Outside scheduled slot: no crawl and no catch-up')
