"""Drive the owner music workflow without selecting a hardware sink."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright


def exercise(page, url, key, source, folder):
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))
    page.goto(url)
    page.get_by_label('Owner key', exact=True).fill(key)
    page.get_by_role('button', name='Connect', exact=True).click()
    page.locator('[data-view=player]').click()
    mode = page.get_by_label('Player workflow')
    upload = page.get_by_label('Music source')
    result = page.get_by_label('Music result')

    def save(name, target):
        result.select_option(name)
        with page.expect_download() as download:
            page.locator('#saveMusic').click()
        download.value.save_as(folder / target)

    def run():
        page.locator('#musicRun').click()
        expect(page.locator('#musicResults')).to_be_visible(timeout=90000)

    for bitrate in ('3', '6'):
        mode.select_option('master')
        upload.set_input_files(source)
        page.get_by_label('Encoding rate').select_option(bitrate)
        run()
        for name in ('clean.ecdc', 'clean-codec.wav', 'side-a.wav', 'side-b.wav'):
            save(name, name)
        page.reload()
        page.locator('[data-view=player]').click()
        expect(result).to_be_visible()
        mode.select_option('sides')
        upload.set_input_files([folder / 'side-b.wav', folder / 'side-a.wav'])
        run()
        for name in ('recovered.ecdc', 'reconstructed.wav', 'report.json'):
            save(name, name)
        assert (folder / 'recovered.ecdc').read_bytes() == (folder / 'clean.ecdc').read_bytes()
        assert (folder / 'clean-codec.wav').read_bytes() == (folder / 'reconstructed.wav').read_bytes()
        report = json.loads((folder / 'report.json').read_text())
        assert report['buffer']['mode'] == 'offline playback model, no audio device'
        mode.select_option('listen')
        upload.set_input_files(folder / 'clean.ecdc')
        run()
        result.select_option('reconstructed.wav')
        page.locator('#monitorMusic').click()
        expect(page.locator('#audio')).to_be_visible()
        expect(page.locator('#audio')).to_have_js_property('ended', True, timeout=16000)
        for width, height in [(1366, 768), (390, 844)]:
            page.set_viewport_size({'width': width, 'height': height})
            geometry = page.evaluate('({width:innerWidth,height:innerHeight, documentWidth:document.documentElement.scrollWidth,documentHeight:document.documentElement.scrollHeight})')
            assert geometry['documentHeight'] <= height and geometry['documentWidth'] <= width, geometry
        page.set_viewport_size({'width': 1366, 'height': 768})
    mode.select_option('sides')
    upload.set_input_files([folder / 'side-a.wav', folder / 'side-a.wav'])
    page.locator('#musicRun').click()
    expect(page.locator('#status')).to_contain_text('Music job failed', timeout=90000)
    expect(page.locator('#musicResults')).to_be_hidden()
    assert not errors, errors


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('url')
    parser.add_argument('key', type=Path)
    parser.add_argument('wav', type=Path)
    args = parser.parse_args()
    with sync_playwright() as session, TemporaryDirectory() as tmp:
        browser = session.chromium.launch()
        exercise(browser.new_page(reduced_motion='reduce'), args.url, args.key.read_text().strip(), args.wav, Path(tmp))
        browser.close()
    print('Browser master, reverse-side replay, monitor and duplicate rejection passed at both rates.')
