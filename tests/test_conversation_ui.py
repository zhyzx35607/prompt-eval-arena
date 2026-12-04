from collections import Counter
from html.parser import HTMLParser
from pathlib import Path


class ElementIds(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = []

    def handle_starttag(self, tag, attrs):
        element_id = dict(attrs).get("id")
        if element_id:
            self.ids.append(element_id)


def test_conversation_navigation_has_one_editor_and_transcript_view():
    page = Path(__file__).resolve().parents[1] / "src/prompt_arena/static/index.html"
    parser = ElementIds()
    parser.feed(page.read_text(encoding="utf-8"))
    counts = Counter(parser.ids)

    assert all(count == 1 for count in counts.values())
    assert all(counts[element_id] == 1 for element_id in (
        "show-conversations", "conversation-workbench", "saved-conversation",
        "conversation-candidates", "conversation-turns", "run-conversation",
        "conversation-results", "conversation-scoreboard", "conversation-timeline",
    ))
