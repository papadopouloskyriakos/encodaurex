"""Check the public listening catalogue against the sealed edition."""

import json
import unittest
from html.parser import HTMLParser
from pathlib import Path


DOCS = Path(__file__).resolve().parents[1] / "docs"


class PageLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.players = {}

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "a":
            self.links.append(attrs["href"])
            if "data-player" in attrs:
                self.players[attrs["data-player"]] = attrs["href"]


class ListeningPageTests(unittest.TestCase):
    def test_equal_rate_catalogue(self):
        page = PageLinks()
        page.feed((DOCS / "listen.html").read_text())
        files = json.loads((DOCS / "results/mozart-side-a.json").read_text())["listening_clips"]["files"]
        expected = {}
        for passage in ("mozart-k311", "trepak"):
            for variant in ("source", "30", "joint"):
                clip = files[passage][variant]
                expected[clip["file"]] = clip["flac_sha256"]

        manifest = (DOCS / "listening/clips.sha256").read_text().splitlines()
        self.assertCountEqual([line.split() for line in manifest],
                              [[digest, name] for name, digest in expected.items()])
        self.assertEqual({href for href in page.links if href.startswith("listening/clips/")},
                         {"listening/clips/" + name for name in expected})

        release = "https://github.com/papadopouloskyriakos/encodaurex/releases/download/mozart-side-a-1832066059/"
        self.assertEqual(page.players, {
            "quick-five": "listening/clips/mozart-k311-30.flac",
            "quick-source": "listening/clips/mozart-k311-source.flac",
            "full-five": release + "mozart-side-a-five-layer.flac",
            "full-source": release + "mozart-side-a-source.flac",
        })


if __name__ == "__main__":
    unittest.main()
