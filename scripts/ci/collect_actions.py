"""Trusted completed-run collector: no checkout of untrusted PR code."""
import os, subprocess, tempfile, json, time, sys, zipfile
from pathlib import Path
from delivery import upload_serv00, redact

def main():
    repo=os.environ['GITHUB_REPOSITORY']; run=os.environ['TARGET_RUN']; attempt=os.environ['TARGET_ATTEMPT']
    if not run.isdigit() or not attempt.isdigit(): raise ValueError('Invalid run identity')
    base=f'repos/{repo}/actions/runs/{run}'
    with tempfile.TemporaryDirectory() as tmp:
        p=Path(tmp); gaps=[]
        for name,endpoint in [('run.json',base),('jobs.json',base+f'/attempts/{attempt}/jobs?per_page=100'),('logs.zip',base+f'/attempts/{attempt}/logs')]:
            for n in range(3):
                r=subprocess.run(['gh','api',endpoint],capture_output=True,timeout=120)
                if r.returncode==0 and r.stdout:
                    if name=='logs.zip':
                        import io
                        try:
                            with zipfile.ZipFile(io.BytesIO(r.stdout)) as z:
                                with zipfile.ZipFile(p/name,'w',zipfile.ZIP_DEFLATED) as out:
                                    for member in z.infolist():
                                        if not member.is_dir(): out.writestr(member.filename,redact(z.read(member)))
                            break
                        except zipfile.BadZipFile: pass
                    else:
                        (p/name).write_bytes(redact(r.stdout));break
                time.sleep(2**n)
            else: gaps.append(name+' unavailable from API')
        gaps.append('Collector own terminal/setup logs and provider-internal or expired logs are not available here. Reports generated on runner are uploaded separately if runner survives.')
        (p/'collection-status.json').write_text(json.dumps({'run':run,'attempt':attempt,'gaps':gaps},indent=2))
        archive=p/f'actions-{run}-{attempt}-full-logs.zip'
        with zipfile.ZipFile(archive,'w',zipfile.ZIP_DEFLATED) as z:
            for f in p.iterdir():
                if f!=archive:z.write(f,f.name)
        upload_serv00(archive)
        print('Completed run logs uploaded; gaps:',gaps)
if __name__=='__main__': main()
