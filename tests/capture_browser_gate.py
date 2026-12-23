"""Download and reimport the original trial WAV. Never open an audio device."""

import argparse
import io
import json
import struct
import wave
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


def damaged_fixture():
    buffer = io.BytesIO()
    with wave.open(buffer, 'wb') as wav:
        wav.setparams((2, 4, 48000, 0, 'NONE', ''))
        wav.writeframes(struct.pack('<ii', 4321, -7654) * (48000 * 25))
    raw = buffer.getvalue()
    chunk = b'JUNK' + struct.pack('<I', 5) + b'trial\0'
    return raw[:4] + struct.pack('<I', len(raw) + len(chunk) - 8) + raw[8:12] + chunk + raw[12:]


def check(page, url, key):
    base = url.rstrip('/') + '/api/'
    headers = {'Authorization': 'Bearer ' + key}
    failures = []
    page.on('pageerror', lambda error: failures.append(str(error)))
    page.goto(url)
    page.get_by_label('Owner key', exact=True).fill(key)
    page.get_by_role('button', name='Connect', exact=True).click()
    expect(page.locator('#access')).to_be_hidden()

    def state():
        return page.request.get(base + 'state', headers=headers).json()

    def import_wav(data):
        page.locator('[data-view=trial]').click()
        page.locator('#mode').select_option('import')
        page.locator('#file').set_input_files({'name': 'trial.wav', 'mimeType': 'audio/wav', 'buffer': data})
        page.locator('#run').click()

    def save(button):
        with page.expect_download() as event:
            page.locator(button).click()
        download = event.value
        return Path(download.path()).read_bytes(), download.suggested_filename

    original = damaged_fixture()
    import_wav(original)
    expect(page.locator('#results')).to_be_visible()
    expect(page.locator('#verdict')).to_have_text('Trial did not pass')
    first_id = state()['capture_id']
    endpoint = base + 'capture/' + first_id + '.wav'
    assert page.request.get(endpoint).status == 401
    part = page.request.get(endpoint, headers={**headers, 'Range': 'bytes=90000-210099'})
    assert part.status == 206 and part.body() == original[90000:210100]
    assert 'no-store' in part.headers['cache-control'] and part.headers['content-type'] == 'audio/wav'
    page.reload()
    expect(page.locator('#saveCapture')).to_be_visible()
    page.set_viewport_size({'width': 390, 'height': 844})
    assert page.evaluate('document.documentElement.scrollHeight <= innerHeight && document.documentElement.scrollWidth <= innerWidth')
    captured, filename = save('#saveCapture')
    report, report_name = save('#export')
    assert captured == original and Path(filename).with_suffix('.json').name == report_name
    first_report = json.loads(report)
    assert first_report['verdict'] == 'fail' and first_report['source'] == 'Imported WAV'

    import_wav(captured)
    expect(page.locator('#results')).to_be_visible()
    assert state()['capture_id'] != first_id and page.request.get(endpoint, headers=headers).status == 404
    assert json.loads(save('#export')[0]) == first_report

    reference = page.request.get(base + 'stimulus', headers=headers).body()
    import_wav(reference)
    expect(page.locator('#results')).to_be_visible()
    expect(page.locator('#verdict')).to_have_text('Clean pass')
    assert save('#saveCapture')[0] == reference
    last_id = state()['capture_id']
    import_wav(b'not a WAV' * 10)
    expect(page.locator('#status')).to_contain_text('invalid or unsupported capture')
    assert not state().get('capture_id')
    assert page.request.get(base + 'capture/' + last_id + '.wav', headers=headers).status == 404
    page.locator('#mode').select_option('simulate')
    page.locator('#run').click()
    expect(page.locator('#results')).to_be_visible()
    expect(page.locator('#verdict')).to_have_text('Clean pass')
    expect(page.locator('#saveCapture')).to_be_hidden()
    assert not failures, failures


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('url')
    parser.add_argument('key_file', type=Path)
    args = parser.parse_args()
    expect.set_options(timeout=20000)
    with sync_playwright() as session:
        browser = session.chromium.launch()
        check(browser.new_page(reduced_motion='reduce'), args.url, args.key_file.read_text().strip())
        browser.close()
    print('Capture downloads, failed-trial reimport, authentication and expiry passed.')
