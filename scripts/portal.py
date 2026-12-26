"""Verify the published WordPress cards and their articles."""

from html import unescape
from html.parser import HTMLParser
import re
from urllib.parse import urlsplit
from xml.etree import ElementTree


class Cards(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_card = False
        self.links = []

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "article":
            self.in_card = "lesson-card" in values.get("class", "").split()
        if tag == "a" and self.in_card and values.get("href"):
            self.links.append(values["href"])

    def handle_endtag(self, tag):
        if tag == "article":
            self.in_card = False


def verify_portal(materials, host, fetch):
    namespace = "{http://wordpress.org/export/1.2/}"
    items = ElementTree.parse(materials).findall("./channel/item")
    expected = [(node.findtext(namespace + "post_name"), node.findtext("title")) for node in items]
    cards = Cards()
    cards.feed(fetch(f"https://{host}/"))
    if len(cards.links) != 11 or len(set(cards.links)) != 11 or len(expected) != 11:
        raise RuntimeError(f"Ожидалось 11 уникальных плиток, получено {len(cards.links)}")
    for (slug, title), url in zip(expected, cards.links, strict=True):
        parts = urlsplit(url)
        if (parts.scheme, parts.netloc, parts.path) != ("https", host, f"/articles/{slug}/"):
            raise RuntimeError(f"Неверная ссылка плитки {slug}")
        heading = re.search(r"<article>\s*<h2>(.*?)</h2>", fetch(url), flags=re.S)
        if not heading or unescape(heading[1]).strip() != title:
            raise RuntimeError(f"Материал плитки {slug} не совпадает с заданием")
        yield slug
