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
    cards.feed(fetch(f"http://{host}/"))
    if len(cards.links) != 12 or len(set(cards.links)) != 12 or len(expected) != 12:
        raise RuntimeError(f"Ожидалось 12 уникальных плиток, получено {len(cards.links)}")
    for (slug, title), url in zip(expected, cards.links, strict=True):
        parts = urlsplit(url)
        if (parts.scheme, parts.netloc, parts.path) != ("http", host, f"/articles/{slug}/"):
            raise RuntimeError(f"Неверная ссылка плитки {slug}")
        heading = re.search(r"<article>\s*<h2>(.*?)</h2>", fetch(url), flags=re.S)
        if not heading or unescape(heading[1]).strip() != title:
            raise RuntimeError(f"Материал плитки {slug} не совпадает с заданием")
        yield slug


def verify_access(host, request):
    http = f"http://{host}"
    https = f"https://{host}"
    for path in ("/wp-login.php", "/wp-admin/"):
        status, headers, _ = request(http + path)
        if status != 301 or headers.get("Location") != https + path:
            raise RuntimeError(f"HTTP не перенаправил {path} на HTTPS")
    for path in ("/", "/wp-login.php"):
        status, _, _ = request(http + path, method="POST")
        if status != 405:
            raise RuntimeError(f"HTTP-запрос POST к {path} не отклонён")
    status, _, _ = request(http + "/?rest_route=/wp/v2/posts")
    if status != 404:
        raise RuntimeError("HTTP пропустил запрос к API WordPress")
    status, _, stylesheet = request(http + "/wp-content/themes/otus-portal/style.css")
    if status != 200 or "Theme Name:" not in stylesheet:
        raise RuntimeError("Таблица стилей портала недоступна по HTTP")
    status, _, login = request(https + "/wp-login.php")
    if status != 200 or 'id="loginform"' not in login:
        raise RuntimeError("Форма входа WordPress недоступна по HTTPS")
    status, headers, _ = request(https + "/wp-admin/")
    redirect = urlsplit(headers.get("Location", ""))
    if status not in (301, 302, 303) or (
        redirect.scheme, redirect.netloc, redirect.path
    ) != ("https", host, "/wp-login.php"):
        raise RuntimeError("Админка не перенаправила гостя на HTTPS-форму входа")
