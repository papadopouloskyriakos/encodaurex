"""Compare native ECDC, PCM and two-side decisions with the independent reference."""

import argparse
import json
from pathlib import Path
import subprocess
import tempfile
import wave

import numpy as np
import torch
from encodec.compress import compress

from encodaurex.codec import code_frames, load_audio, load_model, music_file
from encodaurex.player import recover_sides, timing_report


def check(args, folder):
    def run(*arguments):
        return json.loads(subprocess.check_output([args.binary, *arguments], text=True))

    model, _ = load_model(args.weights)
    full = folder / 'full.wav'
    music_file(full, 1)
    with wave.open(str(full)) as source:
        params, raw = source.getparams(), source.readframes(source.getnframes())
    for count in (1, 319, 320, 481, 47520, 47681, 47840, 48000):
        source = folder / f'source-{count}.wav'
        with wave.open(str(source), 'wb') as target:
            target.setparams(params)
            target.writeframes(raw[:count * 4])
        for bandwidth in (3, 6):
            model.set_target_bandwidth(bandwidth)
            encoded = folder / f'{count}-{bandwidth}.ecdc'
            run('codec', 'encode', source, encoded, '--model', args.encoder, '--bandwidth', str(bandwidth))
            with torch.inference_mode():
                reference = code_frames(compress(model, load_audio(source), use_lm=False))
                actual = code_frames(encoded.read_bytes())
                assert len(actual) == len(reference)
                for (codes, scale), (wanted, rms) in zip(actual, reference):
                    assert torch.equal(codes, wanted), (count, bandwidth)
                    torch.testing.assert_close(scale, rms, rtol=2e-5, atol=1e-10)
                # Trim each segment to the recorded sample count before overlap-add.
                audio = torch.zeros(2, count)
                denominator = torch.zeros(count)
                width = reference[0][0].shape[-1] * 320
                weights = .5 - (torch.arange(1, width + 1) / (width + 1) - .5).abs()
                for index, frame in enumerate(reference):
                    offset = index * 47520
                    decoded = model._decode_frame(frame)[0]
                    size = min(decoded.shape[-1], count - offset)
                    audio[:, offset:offset + size] += decoded[:, :size] * weights[:size]
                    denominator[offset:offset + size] += weights[:size]
                pcm = ((audio / denominator).T * 32768).round().clamp(-32768, 32767).numpy()
            wav = encoded.with_suffix('.wav')
            run('cpu', 'decode', encoded, wav, '--model', args.decoder)
            with wave.open(str(wav)) as stream:
                assert stream.getnframes() == count
                native = np.frombuffer(stream.readframes(count), '<i2').reshape(-1, 2)
            assert np.abs(pcm - native).max() <= 1, (count, bandwidth)
    demo = folder / 'demo'
    report = run('player', 'demo', demo, '--encoder', args.encoder, '--model', args.decoder, '--seconds', '6')
    assert report['container_exact'] and report['reconstructed_wav_exact']
    assert report['negative_buffer']['outcome'] == 'underrun'
    reception = report['reception']
    for timing in (report['buffer'], report['negative_buffer']):
        wanted = timing_report((demo / 'recovered.ecdc').read_bytes(), dict(reception, sides=reception['reception']),
                               timing['flip_seconds'], timing['reserve_seconds'], timing['capacity_bytes'],
                               timing['decode_seconds_per_segment'], timing['cold_decoder_start_seconds'])
        for key in ('startup_seconds', 'gap_seconds', 'peak_encoded_bytes', 'peak_decoded_seconds', 'finish_seconds'):
            assert abs(wanted[key] - timing[key]) < 1e-6, key
        assert timing['flip_pass'] == wanted['flip_pass']
    record = folder / 'record'
    run('player', 'record', full, record, '--encoder', args.encoder, '--model', args.decoder)
    target = folder / 'python.ecdc'
    recover_sides([record / 'side-b.wav', record / 'side-a.wav'], target)
    assert target.read_bytes() == (record / 'clean.ecdc').read_bytes()
    for inputs in [(record / 'side-a.wav', record / 'side-a.wav'), (record / 'side-b.wav', full)]:
        rejected = folder / 'rejected'
        assert subprocess.run([args.binary, 'player', 'replay', *inputs, rejected, '--model', args.decoder],
                              capture_output=True).returncode != 0 and not rejected.exists()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    for field in ('binary', 'weights', 'encoder', 'decoder'):
        parser.add_argument(field, type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as work:
        check(args, Path(work))
    print('16 real-model rate/length cases, waveform, two-side interoperability and timing gates passed.')
