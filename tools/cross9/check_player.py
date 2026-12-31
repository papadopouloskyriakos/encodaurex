"""Exercise the real player CLI on complete archived progressive releases."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import wave

import numpy as np

from music import STRIDE


def pcm(directory):
    with wave.open(str(directory / 'accepted.wav'), 'rb') as wav:
        assert (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) == (2, 2, 48000)
        return np.frombuffer(wav.readframes(wav.getnframes()), '<i2').reshape(-1, 2)


def main():
    if not __debug__:
        raise RuntimeError('qualification requires Python assertions')
    p = argparse.ArgumentParser(description=__doc__)
    for name in ('groups', 'model', 'out'):
        p.add_argument(name, type=Path)
    p.add_argument('--clock-library', type=Path, help='also exercise the native clock on the final segment')
    a = p.parse_args()
    a.out.mkdir(mode=0o700)
    events = [json.loads(line) for line in (a.groups / 'events.jsonl').read_text().splitlines()]
    final = events[-1]
    assert final['end'] and final['complete']
    edition = final['edition']
    prefix = events[:next(i for i, e in enumerate(events) if e.get('first_gid') == 9)]
    starts = prefix[:2]
    assert [e['role'] for e in starts] == ['START'] * 2
    results = []

    def command(name, fence):
        return [sys.executable, str(Path(__file__).with_name('play.py')), '--edition', str(edition),
                '--model', str(a.model), '--blocks', str(a.groups), '--out', str(a.out / name),
                '--fast', '--resume-after-segment', str(fence), '--timeout', '1']

    def run(name, rows, expected, fence=-1):
        data = ''.join(json.dumps(row) + '\n' for row in rows).encode()
        with (a.out / (name + '.log')).open('xb') as log:
            child = subprocess.run(command(name, fence), input=data, stdout=log, stderr=subprocess.STDOUT, timeout=30)
        receipt = json.loads((a.out / name / 'receipt.json').read_text())
        assert child.returncode == expected, (name, receipt)
        assert receipt['outcome'] == ('COMPLETE' if expected == 0 else 'PARTIAL')
        assert bool(receipt['reasons']) == bool(expected)
        results.append(dict(case=name, exit=expected, reasons=receipt['reasons']))
        return receipt

    def partial(rows):
        import hashlib
        source = b''.join((a.groups / e['file']).read_bytes() for e in rows if 'file' in e)
        return dict(end=True, edition=edition, complete=False, controls=[e['control'] for e in rows if 'control' in e],
                    ordered_available_bytes=len(source), sha256=hashlib.sha256(source).hexdigest(), reason='intentional cut')

    # Consume the entire source row history and render the last original segment.
    fence = 1752
    run('verified', events, 0, fence)
    archive = a.out/'verified.jsonl'
    archive.write_text(''.join(json.dumps(row)+'\n' for row in events))
    name = 'archived-input'
    with (a.out/(name+'.log')).open('xb') as log:
        child = subprocess.run(command(name, fence) + ['--input', str(archive)],
                               stdout=log, stderr=subprocess.STDOUT, timeout=30)
    assert child.returncode == 0 and np.array_equal(pcm(a.out/name), pcm(a.out/'verified'))
    results.append(dict(case=name, exit=0))
    for name, changes in [('receiver-partial', {'complete': False}), ('wrong-count', {'ordered_available_bytes': 0}),
                          ('wrong-digest', {'sha256': '0' * 64})]:
        run(name, events[:-1] + [final | changes], 3, fence)
    run('legacy', events[:-1] + [dict(end=True, controls=final['controls'])], 3, fence)
    run('missing-end', events[:-2] + [final], 3, fence)
    run('repeated-end', events[:-1] + events[-2:], 3, fence)
    run('wrong-role', events[:-2] + [events[-2] | {'role': 'PRIMARY'}, final], 3, fence)
    run('extra-start', [row | {'role':'START'} if row.get('control') == 60004 else row
                        for row in events], 3, fence)
    run('duplicate-terminal', events + [final], 3, fence)
    for name, rows in [('empty-eof', []), ('start-eof', starts), ('before-audio', starts+[partial(starts)])]:
        receipt = run(name, rows, 3)
        assert receipt['received_music_frames'] == 0 and receipt['first_pcm_ready_s'] is None
        assert len(pcm(a.out/name)) == 0
    base = run('prefix', prefix + [partial(prefix)], 3)
    cut = run('after-audio', prefix, 3)
    assert base['received_music_frames'] == cut['received_music_frames'] > 0
    original = pcm(a.out/'prefix')
    assert np.array_equal(original, pcm(a.out/'after-audio'))
    run('restart', prefix + [partial(prefix)], 3, 3)
    assert np.array_equal(original[4*STRIDE+480:], pcm(a.out/'restart')[480:])
    missing = [({k: v for k, v in e.items() if k != 'file'} | {'complete': False, 'checked': 0})
               if e.get('first_gid') == 4 else e for e in prefix]
    rec = run('lost-group', missing + [partial(missing)], 3)
    gaps = [e for e in json.loads((a.out/'lost-group/events.json').read_text()) if e['event']=='missing']
    start = gaps[0]['segment'] * STRIDE
    length = sum(g['silence_frames'] for g in gaps)
    after = start + length
    output = pcm(a.out/'lost-group')
    assert rec['missing_source_frames'] == length > 0
    assert not output[start:after].any() and after+480 < len(output)
    assert np.array_equal(output[:start], original[:start])
    assert np.array_equal(output[after+480:], original[after+480:])

    # Keep the write end open for the whole test, including any partial JSON line.
    for name, data in [('silent-pipe', b''), ('partial-line', b'{"edition"')]:
        with (a.out/(name+'.log')).open('xb') as log, subprocess.Popen(
                command(name, -1), stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT) as child:
            try:
                child.stdin.write(data)
                child.stdin.flush()
                deadline = time.monotonic()+8
                while not (a.out/name/'accepted.wav').exists() and time.monotonic()<deadline:
                    time.sleep(.01)
                t = time.monotonic()
                assert child.wait(timeout=1.6) == 3
                elapsed = time.monotonic()-t
                rec = json.loads((a.out/name/'receipt.json').read_text())
                assert 'timed out waiting for input record' in rec['reasons']
                results.append(dict(case=name, exit=3, elapsed_s=elapsed))
            finally:
                if child.poll() is None:
                    child.kill()

    # Deliver both END controls after rendering all requested PCM.
    name = 'delayed-ends'
    with (a.out/(name+'.log')).open('xb') as log, subprocess.Popen(
            command(name, fence), stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT) as child:
        try:
            for part in (events[:-3], events[-3:]):
                child.stdin.write(''.join(json.dumps(e)+'\n' for e in part).encode())
                child.stdin.flush()
                time.sleep(.15)
            child.stdin.close()
            assert child.wait(timeout=6) == 0
            results.append(dict(case=name, exit=0))
        finally:
            if child.poll() is None:
                child.kill()
    # Give the production file writer a real pipe with an open, stalled reader.
    # The player still uses its production decoder, submit loop and drain path.
    for name, fence in [('blocked-submit', -1), ('blocked-drain', 1752), ('blocked-clocked-drain', 1752)]:
        fifo = a.out/(name+'.fifo')
        os.mkfifo(fifo)
        fd = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
        fcntl.fcntl(fd, fcntl.F_SETPIPE_SZ, 4096)
        # Redirect the file path before starting the writer, including its spawned process.
        script = ("import os, sys\n"
                  "sys.path.insert(0, os.path.dirname(sys.argv[1]))\n"
                  "import play\n"
                  "path = sys.argv[2]\n"
                  "sink = play.FileSink\n"
                  "play.FileSink = lambda _, *args: sink(path, *args)\n"
                  "sys.argv = sys.argv[1:2] + sys.argv[3:]\n"
                  "raise SystemExit(play.main())\n")
        cmd = command(name, fence)
        if name == 'blocked-clocked-drain':
            cmd.remove('--fast')
            cmd.extend(['--reserve', '0'])
        try:
            with (a.out/(name+'.log')).open('xb') as log:
                child = subprocess.run([cmd[0], '-c', script, cmd[1], str(fifo), *cmd[2:],
                                        '--input', str(archive), '--slots', '1'],
                                       stdout=log, stderr=subprocess.STDOUT, timeout=8)
        finally:
            os.close(fd)
        receipt = json.loads((a.out/name/'receipt.json').read_text())
        assert child.returncode == 3 and 'timed out waiting for file sink' in receipt['reasons']
        results.append(dict(case=name, exit=3, reasons=receipt['reasons']))
    # A healthy reserve and a progressing audio clock can each exceed the idle timeout.
    name = 'healthy-reserve'
    cmd = command(name, 1751)
    cmd.remove('--fast')
    with (a.out/(name+'.log')).open('xb') as log:
        child = subprocess.run(cmd + ['--input', str(archive), '--reserve', '1.2', '--slots', '1', '--clock-lead-ms', '10'],
                               stdout=log, stderr=subprocess.STDOUT, timeout=8)
    assert child.returncode == 0
    assert json.loads((a.out/name/'receipt.json').read_text())['clock_lead_ms'] == 10
    results.append(dict(case=name, exit=0))
    if a.clock_library:
        name = 'native-clock'
        cmd = command(name, 1752)
        cmd.remove('--fast')
        cmd.extend(['--input', str(archive), '--reserve', '.35', '--clock-lead-ms', '1', '--standby-cpu', str(max(os.sched_getaffinity(0))), '--clock-library', str(a.clock_library)])
        with (a.out/(name+'.log')).open('xb') as log:
            child = subprocess.run(cmd, stdout=log, stderr=subprocess.STDOUT, timeout=8)
        rec = json.loads((a.out/name/'receipt.json').read_text())
        assert child.returncode == 0 and rec['outcome'] == 'COMPLETE'
        assert rec['standby_delay_ms'] == 2 and 0 <= rec['standby_periods'] <= rec['clock_periods']
        assert rec['clock_driver'] == 'native-pwrite' and rec['writer_window_periods'] == 25
        assert rec['hold_frames'] == 0 and rec['clock_periods'] == 44 and rec['received_music_frames'] == 20793
        assert np.array_equal(pcm(a.out/name), pcm(a.out/'verified'))
        results.append(dict(case=name, exit=0, late_writes=rec['writes_over_one_period']))
    (a.out/'results.json').write_text(json.dumps(results, indent=2)+'\n')
    print(f'{len(results)} player scenarios passed')


if __name__ == '__main__':
    main()
