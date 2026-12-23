"""Exercise an installed host console, or an authorized Cubie SSH forward."""

import argparse
import json
from pathlib import Path
import tempfile
from playwright.sync_api import sync_playwright, expect


def check(page, url, key, artifact_dir, physical=False):
    errors=[]
    page.on('pageerror', lambda error: errors.append(str(error)))
    page.goto(url)
    expect(page.get_by_role('dialog')).to_be_visible()
    page.get_by_label('Owner key', exact=True).fill(key)
    page.get_by_role('button',name='Connect',exact=True).click()
    expect(page.locator('#access')).not_to_be_visible()
    for width,height in [(1366,768),(390,844)]:
        page.set_viewport_size({'width':width,'height':height})
        for name in ['trial','player','results']:
            page.locator(f'[data-view={name}]').click()
            assert page.evaluate('document.documentElement.scrollHeight <= innerHeight && document.documentElement.scrollWidth <= innerWidth'), (width,name)
            page.screenshot(path=artifact_dir/f'{width}-{name}.png')
    page.set_viewport_size({'width':1366,'height':768})
    page.locator('[data-view=trial]').click(); page.locator('#mode').select_option('simulate'); page.locator('#run').focus();page.keyboard.press('Enter')
    expect(page.locator('#verdict')).to_have_text('Clean pass'); expect(page.locator('#source')).to_have_text('Simulation')
    with page.expect_download() as download: page.locator('#export').click()
    report=json.loads(Path(download.value.path()).read_text());assert report['recovered_bytes']==4097 and report['source']=='Simulation'
    page.reload(); expect(page.locator('#status')).to_have_text('Job complete.'); expect(page.locator('#verdict')).to_have_text('Clean pass')
    page.locator('[data-view=player]').click();page.locator('#loadAudio').click();expect(page.locator('#audio')).to_be_visible()
    with page.expect_download() as download: page.locator('#downloadWav').click()
    with tempfile.TemporaryDirectory() as work:
        wav=Path(work)/'reference.wav';download.value.save_as(wav)
        page.locator('[data-view=trial]').click();page.locator('#mode').select_option('import');page.locator('#file').set_input_files(wav);page.locator('#run').click();expect(page.locator('#resultsource')).to_have_text('EVIDENCE / IMPORTED WAV');expect(page.locator('#results')).to_be_visible();expect(page.locator('#verdict')).to_have_text('Clean pass')
        page.locator('[data-view=trial]').click();page.locator('#file').set_input_files({'name':'invalid.wav','mimeType':'audio/wav','buffer':b'not a WAV'*10});page.locator('#run').click();expect(page.locator('#status')).to_contain_text('invalid or unsupported capture');
    if physical:
        page.locator('#mode').select_option('cable');page.locator('#run').click();page.locator('#arm button[value=cancel]').click();expect(page.locator('#stop')).to_be_disabled()
        page.locator('#run').click();page.locator('#arm button[value=confirm]').click();expect(page.locator('#stop')).to_be_enabled();page.reload();expect(page.locator('#stop')).to_be_enabled()
        expect(page.locator('#results')).to_be_visible(timeout=55000);expect(page.locator('#resultsource')).to_have_text('EVIDENCE / CABLE');
        with page.expect_download() as download:page.locator('#export').click()
        download.value.save_as(artifact_dir/'physical-cable.json');expect(page.locator('#verdict')).to_have_text('Clean pass');page.screenshot(path=artifact_dir/'cable-result.png')
        with page.expect_download() as capture: page.locator('#saveCapture').click()
        capture.value.save_as(artifact_dir/'physical-cable.wav')
        page.locator('[data-view=trial]').click()
        page.locator('#mode').select_option('cable')
        page.locator('#run').click();page.locator('#arm button[value=confirm]').click()
        expect(page.locator('#stop')).to_be_enabled()
        headers = {'Authorization': 'Bearer ' + key}
        assert page.request.post(url + '/api/run/simulate', headers=headers).status == 409
        page.locator('#stop').click()
        expect(page.locator('#status')).to_contain_text('stopped by operator', timeout=15000)
        assert page.request.get(url + '/api/state', headers=headers).json()['phase'] == 'stopped'
    # Simulate only the transport state. Never send a physical command in this check.
    calls = []
    page.route('**/api/run/*', lambda route: (calls.append(route.request.url), route.abort()))
    recorded = {'phase': 'recorded', 'sequence': 24, 'hardware': True, 'operation': 'record',
                'source': 'Tape · operator selected', 'replay_available': True}
    page.route('**/api/state', lambda route: route.fulfill(json=recorded))
    page.reload()
    expect(page.locator('#mode')).to_have_value('replay')
    page.locator('#run').click()
    expect(page.locator('#armTitle')).to_have_text('Rewind, then play')
    page.locator('#arm button[value=cancel]').click()
    page.locator('#mode').select_option('record')
    expect(page.locator('#run')).to_have_text('Send to deck')
    page.locator('#mode').select_option('replay')
    expect(page.locator('#run')).to_have_text('Capture replay')
    assert not calls and not errors, (calls, errors)


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('url');parser.add_argument('key_file',type=Path);parser.add_argument('artifact_dir',type=Path);parser.add_argument('--physical',action='store_true');args=parser.parse_args();args.artifact_dir.mkdir(exist_ok=True,parents=True)
    with sync_playwright() as session:
        browser=session.chromium.launch();page=browser.new_page(reduced_motion='reduce');check(page,args.url,args.key_file.read_text().strip(),args.artifact_dir,args.physical);browser.close()
    print('Browser flow passed.' )
