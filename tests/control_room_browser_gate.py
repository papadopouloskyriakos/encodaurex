"""Exercise the tab journal, monitor, setup guide and stereo sample without opening audio hardware."""

import argparse
import io
import json
import struct
import wave
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


def fits(page):
    size = page.evaluate('''() => [document.documentElement.scrollWidth, innerWidth,
                                  document.documentElement.scrollHeight, innerHeight]''')
    assert size[0] <= size[1] and size[2] <= size[3], size


def check_repo_link(region):
    link = region.get_by_role('link', name='GitHub repository (opens in a new tab)')
    expect(link).to_be_visible()
    expect(link).to_have_attribute('href', 'https://github.com/papadopouloskyriakos/encodaurex')
    expect(link).to_have_attribute('target', '_blank')
    assert {'noopener', 'noreferrer'} <= set(link.get_attribute('rel').split())


def check(page, url, key):
    errors, hardware_calls = [], []
    page.on('pageerror', lambda error: errors.append(str(error)))
    page.on('request', lambda request: hardware_calls.append(request.url) if
            request.url.endswith(('/run/cable', '/run/record', '/run/replay')) else None)
    page.set_viewport_size({'width': 1366, 'height': 768})
    page.goto(url)
    check_repo_link(page.locator('#access'))
    assert page.request.get(url.rstrip('/') + '/api/state').status == 401
    page.get_by_label('Owner key', exact=True).fill(key)
    page.get_by_role('button', name='Connect', exact=True).click()
    expect(page.locator('#access')).to_be_hidden()
    check_repo_link(page.locator('footer'))
    page.locator('#mode').select_option('cable')
    page.locator('#guideOpen').click()
    expect(page.locator('#guideRoute')).to_contain_text('HAT line-in')
    expect(page.locator('#guideList li')).to_have_count(3)
    page.keyboard.press('Escape')
    page.locator('#mode').select_option('simulate')
    page.locator('#run').click()
    expect(page.locator('#results')).to_be_visible(timeout=30000)
    expect(page.locator('#verdict')).to_have_text('Clean pass')
    page.locator('#showTrace').click()
    expect(page.locator('#meters')).to_have_attribute('aria-label', 'Stereo capture envelope, 96 time bins per channel, from start to end.')
    page.locator('#showLevels').click()
    expect(page.locator('#meterlabel')).to_contain_text('TONE RMS')
    page.locator('#openJournal').click()
    page.locator('#journalFilter').select_option('Simulation')
    page.locator('#runNote').fill('Reference before tape')
    page.reload()
    expect(page.locator('#linkstate')).to_have_text('Owner connected')
    page.locator('[data-view=journal]').click()
    expect(page.locator('#runNote')).to_have_value('Reference before tape')
    with page.expect_download() as receipt:
        page.locator('#journalExport').click()
    saved = json.loads(Path(receipt.value.path()).read_text())
    assert saved['note'] == 'Reference before tape' and saved['source'] == 'Simulation'
    assert saved['report']['exact_bytes'] and saved['report']['recovered_bytes'] == 4097

    silent = io.BytesIO()
    with wave.open(silent, 'wb') as wav:
        wav.setparams((2, 2, 48000, 0, 'NONE', ''))
        wav.writeframes(bytes(5 * 48000 * 4))
    page.locator('[data-view=trial]').click()
    page.locator('#mode').select_option('import')
    page.locator('#file').set_input_files({'name': 'silence.wav', 'mimeType': 'audio/wav', 'buffer': silent.getvalue()})
    page.locator('#run').click()
    expect(page.locator('#results')).to_be_visible(timeout=30000)
    expect(page.locator('#verdict')).to_have_text('Trial did not pass')
    page.locator('#openJournal').click()
    page.locator('#journalFilter').select_option('Imported WAV')
    expect(page.locator('#journalReceipt')).to_contain_text('Trial did not pass')
    page.locator('#compareOpen').click()
    page.locator('#baseline').select_option(saved['id'])
    row = page.get_by_role('row', name='Recovered bytes — 4097')
    expect(row).to_be_visible()
    page.keyboard.press('Escape')
    page.locator('#journalFilter').select_option('Tape · operator selected')
    expect(page.locator('#journalEmpty')).to_be_visible()
    page.locator('#journalFilter').select_option('Simulation')

    for width, height in [(1280, 720), (390, 844)]:
        page.set_viewport_size({'width': width, 'height': height})
        for name in ['trial', 'player', 'results', 'journal']:
            page.locator(f'[data-view={name}]').click()
            fits(page)
    page.locator('#inspectOpen').click()
    expect(page.locator('#source')).to_have_text('Simulation')
    page.locator('#showTrace').click()
    expect(page.locator('#meterlabel')).to_contain_text('ENVELOPE')
    page.keyboard.press('Escape')
    expect(page.locator('#inspectOpen')).to_be_focused()
    page.locator('[data-view=player]').click()
    page.locator('#musicMode').select_option('master')
    page.locator('#useDemo').click()
    sample = bytes(page.locator('#musicInput').evaluate('(input) => input.files[0].arrayBuffer().then(buffer => Array.from(new Uint8Array(buffer)))'))
    with wave.open(io.BytesIO(sample), 'rb') as wav:
        assert wav.getparams()[:4] == (2, 2, 48000, 48000)
        left, right = zip(*struct.iter_unpack('<hh', wav.readframes(48000)))
        assert max(left[:24000]) > 0 and not any(right[:24000])
        assert not any(left[24000:]) and max(right[24000:]) > 0
    expect(page.locator('#musicResults')).to_be_hidden()
    if page.locator('#musicRun').is_enabled():
        page.locator('#musicRun').click()
        expect(page.locator('#musicResults')).to_be_visible(timeout=90000)
        expect(page.locator('#musicAsset option')).to_have_count(5)
        fits(page)
    page.locator('#lock').click()
    expect(page.locator('#access')).to_be_visible()
    assert page.evaluate("sessionStorage.getItem('ea-owner') === null && sessionStorage.getItem('ea-journal') === null")
    assert not errors and not hardware_calls, (errors, hardware_calls)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('url')
    parser.add_argument('key', type=Path)
    args = parser.parse_args()
    with sync_playwright() as session:
        browser = session.chromium.launch()
        check(browser.new_page(reduced_motion='reduce'), args.url, args.key.read_text().strip())
        browser.close()
    print('Control room flows passed.')
