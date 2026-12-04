"""Pure HTML observation of borrow links; no navigation or admission."""
from html.parser import HTMLParser


class Links(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.hrefs = []
        self.forms = 0
        self.post_forms = 0
        self.form_actions = 0

    def handle_starttag(self, tag, attrs):
        attrs = {str(k).casefold(): v for k, v in attrs if k is not None}
        if tag.casefold() == "a":
            href = attrs.get("href")
            if type(href) is str and href.strip():
                self.hrefs.append(href.strip())
        elif tag.casefold() == "form":
            self.forms += 1
            if str(attrs.get("method") or "").casefold() == "post":
                self.post_forms += 1
            if type(attrs.get("action")) is str and attrs["action"].strip():
                self.form_actions += 1


def parse_borrow_links(html_view: str) -> Links:
    links = Links()
    links.feed(html_view[:2_000_000])
    return links
