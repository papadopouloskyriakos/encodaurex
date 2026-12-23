"""Run against an explicitly selected native build, without audio devices."""

import hashlib
import json
import os
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import unittest
import wave

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from encodaurex import modem, transport


class NativeBench(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.binary = Path(os.environ['ENCODAUREX_NATIVE']).resolve()
        cls.tmp = tempfile.TemporaryDirectory()
        cls.directory = Path(cls.tmp.name)
        cls.original = cls.directory / 'trial.wav'
        subprocess.run([cls.binary, 'trial', 'prepare', cls.original], check=True, stdout=subprocess.DEVNULL)
        with wave.open(str(cls.original)) as source:
            cls.pcm = np.frombuffer(source.readframes(source.getnframes()), '<i2').reshape(-1, 2)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def invoke(self, *args, code=0):
        result = subprocess.run([self.binary, *args], capture_output=True, timeout=30)
        self.assertEqual(result.returncode, code, result.stderr.decode() + result.stdout.decode()[:300])
        return json.loads(result.stdout or '{}')

    def check_capture(self, name, pcm, verdict):
        path = self.directory / (name + '.wav')
        with wave.open(str(path), 'wb') as target:
            target.setparams((2, pcm.dtype.itemsize, 48000, 0, 'NONE', 'not compressed'))
            target.writeframes(pcm.tobytes())
        result = self.invoke('trial', 'analyze', path, code=int(verdict == 'fail'))
        self.assertEqual(result['verdict'], verdict, result)
        return result

    def test_transport_both_directions(self):
        for size in (0, 1, 4097, 9000):
            for version, reference in ((1, modem), (2, transport)):
                with self.subTest(size=size, version=version), tempfile.TemporaryDirectory() as work:
                    base = Path(work)
                    data = random.Random(81).randbytes(size)
                    (base / 'data').write_bytes(data)
                    opts = ['--format', 'v' + str(version)]
                    self.invoke('encode', *opts, base/'data', base/'native.wav')
                    reference.decode_file(base/'native.wav', base/'a')
                    self.assertEqual((base/'a').read_bytes(), data)
                    reference.encode_file(base/'data', base/'reference.wav')
                    self.assertEqual((base/'reference.wav').read_bytes(), (base/'native.wav').read_bytes())
                    self.invoke('decode', *opts, base/'reference.wav', base/'b')
                    self.assertEqual((base/'b').read_bytes(), data)
                    self.invoke('decode', *opts, base/'reference.wav', base/'a', code=2)

    def test_original_physical_fixture(self):
        with tempfile.TemporaryDirectory() as work:
            base = Path(work)
            with wave.open(str(base/'modem.wav'), 'wb') as target:
                target.setparams((2,2,48000,0,'NONE','not compressed'))
                target.writeframes(self.pcm[158400:158400+342616].tobytes())
            transport.decode_file(base/'modem.wav', base/'actual')
            self.assertEqual(hashlib.sha256((base/'actual').read_bytes()).hexdigest(),
                             'fdc4b5e1af4a8860911f962880426f609cd36a0dddccb8ec498d5822d73fea3b')

    def test_unknown_start_gain_hiss_speed(self):
        speed = 1.017
        time = np.arange(0, len(self.pcm)-1, speed)
        positions = time + 6*np.sin(2*np.pi*time/48000*.55)
        signal = np.stack([np.interp(positions, np.arange(len(self.pcm)), channel) for channel in self.pcm.T],axis=-1)
        signal = np.pad(signal,((48000*4,48000*3),(0,0)))
        signal = signal * [.075, .12] + np.random.default_rng(92).normal(0,3,signal.shape)
        result = self.check_capture('slow-start', np.rint(signal*65536).astype('<i4'), 'pass_clean')
        self.assertAlmostEqual(result['speed_difference_percent'], 1.7, delta=.18)

    def test_failures(self):
        for name, pcm in [('swapped', self.pcm[:,::-1]), ('duplicate',self.pcm[:,[0,0]]),
                          ('missing',self.pcm*np.array([1,0],dtype='<i2')),
                          ('truncated',self.pcm[:48000*8]), ('silence',self.pcm*0),
                          ('partial-end',self.pcm[:-27840]),
                          ('no-run-out',self.pcm[:-24000]),
                          ('short-end-with-silence',np.pad(self.pcm[:-27840],((0,48000),(0,0)))),
                          ('ambiguous',np.concatenate([self.pcm,self.pcm]))]:
            with self.subTest(name=name):
                result=self.check_capture(name, pcm, 'fail')
                if name=='swapped': self.assertEqual(result['channel_order'],'swapped')
                if name=='duplicate': self.assertEqual(result['channel_order'],'duplicated')
                if name=='missing': self.assertEqual(result['channel_order'],'missing')
        clipped=self.pcm.copy();clipped[64000,0]=32767
        result=self.check_capture('clipped',clipped,'fail')
        self.assertTrue(result['exact_bytes']);self.assertEqual(result['clipped_samples'],1)

    def test_repairs(self):
        packets=self.invoke('scan',self.original)['packets']
        chosen=[item for item in packets if item['kind']==1 and item['group']==0]
        altered=self.pcm.copy()
        for idx,item in enumerate(chosen[:2]):
            start=round(48000*(item['start']+.15));altered[start:start+3840]=0
            expected='pass_repaired' if idx==0 else 'fail'
            result=self.check_capture('drop'+str(idx),altered,expected)
            if idx==0:
                self.assertEqual(result['repaired_blocks'],1);self.assertTrue(result['exact_bytes'])
        self.assertEqual(len(chosen),4)

if __name__=='__main__': unittest.main()
