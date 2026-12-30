"""Independent post-assembly comparison and binding to physical hardware evidence."""
import argparse,hashlib,json,os,subprocess,sys,time
from pathlib import Path
from datetime import datetime,timezone
here=Path(__file__).resolve().parent
def read(f):return json.loads(f.read_text())
def sha(p):
    with p.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def write(p,d):
    with p.open('x') as f:json.dump(d,f,indent=2);f.write('\n')
def now():return datetime.now(timezone.utc).isoformat()
if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('out','adc','reference_tape','write_receipt','read_receipt'): parser.add_argument(name,type=Path)
    args=parser.parse_args()
    root,adc,ref,wr,rd=[getattr(args,n).resolve() for n in ('out','adc','reference_tape','write_receipt','read_receipt')]
    if not __debug__: raise RuntimeError('The receiver verifier requires Python assertions')
    os.umask(0o077)
    t=time.monotonic()
    a=read(root/'blind-assembly.json');seal=read(root/'candidate-seal.json')
    assert sha(root/'blind-ordered-available.bin')==a['sha256']
    if sha(adc) != seal['adc_sha256']:
        raise ValueError('ADC differs from the blind candidate seal')
    observations = root/'observed'
    current = {str(p.relative_to(observations)):sha(p) for p in observations.glob('*/*.json')}
    if current != seal['observations']:
        raise ValueError('Observation inventory differs from the blind candidate seal')
    write(root/'begin-comparison.json',dict(utc=now(),assembly_sha256=sha(root/'blind-assembly.json'),candidate_seal_sha256=sha(root/'candidate-seal.json')))
    env=dict(os.environ,OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='1',MKL_NUM_THREADS='1')
    subprocess.run([sys.executable,here/'runtime/frozen/cross_grade.py',ref,root/'observed',root/'grade.json','--payload-out',root/'verified.bin'],env=env,check=True)
    subprocess.run([sys.executable,here/'check_physical.py',ref,adc,root/'observed',root/'grade.json',wr,rd,root/'certification.json'],env=env,check=True)
    cert=read(root/'certification.json');g=read(root/'grade.json');v=g['arms']['with_retry']
    assert a['checked_coded']==v['checked_physical_rows'] and a['sha256']==v['recovered_sha256']
    reference=(ref/'source.bin').read_bytes();actual=(root/'blind-ordered-available.bin').read_bytes()
    missing=set(a['missing_indices']);assert len(actual)+368*len(missing)==len(reference)
    filtered=b''.join(reference[i:i+368] for i in range(0,len(reference),368) if i//368 not in missing)
    wrong=sum(x!=y for x,y in zip(actual,filtered,strict=True));passed=cert['arms']['with_retry']['physical_pass']
    if passed:assert not missing and not wrong and actual==(root/'verified.bin').read_bytes()==reference
    write(root/'verification.json',dict(utc=now(),wall_s=time.monotonic()-t,passed=passed,distinct_exact_bytes=len(actual)-wrong,missing_bytes=len(missing)*368,wrong_bytes_present=wrong,
          exact_controls=len(g['matched_control_ids']),complete_blocks=v['complete_blocks'],checked_coded=a['checked_coded'],direct_source=a['direct_source'],outer_repaired=a['outer_repaired'],
          source_sha256=cert['source_sha256'],adc_sha256=cert['adc_sha256'],sealed_available_sha256=a['sha256'],certification_sha256=sha(root/'certification.json')))
    if not passed:sys.exit(2)
