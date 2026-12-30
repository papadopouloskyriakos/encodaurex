"""First stage of the cold receiver. Scan the entire WAV for protected allocations."""
import argparse,json,os,sys,time,hashlib
from datetime import datetime,timezone
from pathlib import Path
for k in ('OPENBLAS_NUM_THREADS','OMP_NUM_THREADS','MKL_NUM_THREADS','NUMEXPR_NUM_THREADS'):os.environ[k]='1'
here=Path(__file__).resolve().parent
sys.path.insert(0,str(here/'runtime/frozen'))
import clock_rx as cc
def clocks():
    c=os.times();return time.monotonic(),c.user+c.system+c.children_user+c.children_system
def timed(a):return dict(zip(('wall_s','cpu_s'),[b-v for b,v in zip(clocks(),a)]))
if __name__=='__main__':
    if not __debug__: raise RuntimeError('The frozen receiver requires Python assertions')
    parser=argparse.ArgumentParser()
    parser.add_argument('wav',type=Path);parser.add_argument('out',type=Path);parser.add_argument('--workers',type=int,default=16)
    a=parser.parse_args();dest=a.out.resolve();adc=a.wav.resolve()
    if not 1<=a.workers<=16:parser.error('1..16 workers required')
    os.chdir(here/'runtime/frozen');dest.mkdir(mode=0o700)
    os.umask(0o077)
    stamp=datetime.now(timezone.utc).isoformat();t=clocks()
    cc.chirp_locator.fine_tags=cc.wide_headers.fine_tags;cc.chirp_locator.header=cc.header_at_chirp
    cc.chirp_locator.locate(adc,dest/'headers.json',None,a.workers)
    def sha(path):
        with path.open('rb') as fp:return hashlib.file_digest(fp,'sha256').hexdigest()
    adc_sha256=sha(adc);headers_sha256=sha(dest/'headers.json')
    (dest/'header-timing.json').write_text(json.dumps(dict(start=stamp,end=datetime.now(timezone.utc).isoformat(),workers=a.workers,adc_sha256=adc_sha256,headers_sha256=headers_sha256,**timed(t)),indent=2)+'\n')
