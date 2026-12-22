"""The search summary: every bibliography entry that matches the query, sorted and without duplicates."""

from __future__ import annotations

import html
import re
from html.parser import HTMLParser
from typing import Dict, Iterable, List, Optional, Set, Tuple

from helper.cleanup.htmlcleaner import strip_document_wrapper
from helper.search import fold_text

# Block elements delimit one publication entry from the next.
BLOCK_TAGS = frozenset(
    {
        "p", "div", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "table", "thead", "tbody", "tfoot",
        "tr", "td", "th", "blockquote", "pre", "dl", "dt", "dd", "section", "article", "figure", "figcaption",
    }
)  # fmt: skip
VOID_TAGS = frozenset(
    {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
)
TAG = re.compile(r"<[^>]+>")


def plain_text(fragment: str) -> str:
    """Visible text of an HTML fragment, whitespace collapsed."""
    return " ".join(html.unescape(TAG.sub("", fragment)).split())


def fold_entry(fragment: str) -> str:
    """The text an entry is matched, sorted and deduplicated by: folded plain text."""
    return fold_text(plain_text(fragment))


class _EntryParser(HTMLParser):
    """Split a stored bibliography into its entries, keeping each entry's inner HTML as stored.

    A block element starts and ends an entry (nested blocks split their outer entry, so list items and table
    rows are entries of their own). Text outside any block is an entry per line: a <br> or a newline ends it.
    Entities are kept verbatim in the HTML, so the matching text is taken from the unescaped fragment later.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.entries: List[str] = []
        self._buffer: List[str] = []
        self._blocks: List[str] = []

    def _flush(self) -> None:
        fragment = "".join(self._buffer).strip()
        self._buffer = []
        if fragment and plain_text(fragment):
            self.entries.append(fragment)

    def handle_starttag(self, tag, attrs):
        if tag in BLOCK_TAGS:
            self._flush()
            self._blocks.append(tag)
        elif tag == "br" and not self._blocks:
            self._flush()
        else:
            self._buffer.append(self.get_starttag_text() or "")

    def handle_startendtag(self, tag, attrs):
        if tag in BLOCK_TAGS or (tag == "br" and not self._blocks):
            self._flush()
        else:
            self._buffer.append(self.get_starttag_text() or "")

    def handle_endtag(self, tag):
        if tag in BLOCK_TAGS:
            self._flush()
            if tag in self._blocks:
                while self._blocks and self._blocks.pop() != tag:
                    pass
        elif tag not in VOID_TAGS:
            self._buffer.append(f"</{tag}>")

    def handle_data(self, data):
        if not self._blocks and "\n" in data:  # loose text: every line is an entry
            *lines, last = data.split("\n")
            for line in lines:
                self._buffer.append(line)
                self._flush()
            self._buffer.append(last)
        else:
            self._buffer.append(data)

    def handle_entityref(self, name):
        self._buffer.append(f"&{name};")

    def handle_charref(self, name):
        self._buffer.append(f"&#{name};")


def bibliography_entries(bibliography: Optional[str]) -> List[str]:
    """The publication entries of one stored bibliography, in stored order, as HTML fragments."""
    parser = _EntryParser()
    parser.feed(strip_document_wrapper(bibliography or ""))
    parser.close()
    parser._flush()  # text after the last block (or an unclosed block)
    return parser.entries


def folded_entries(bibliography: Optional[str]) -> List[Tuple[str, str]]:
    """The bibliography's entries as (folded plain text, stored HTML), deduplicated by folded text, in stored order."""
    seen: Set[str] = set()
    result: List[Tuple[str, str]] = []
    for entry in bibliography_entries(bibliography):
        folded = fold_entry(entry)
        if folded not in seen:
            seen.add(folded)
            result.append((folded, entry))
    return result


def summary_entries(bibliographies: Iterable[Optional[str]], query: str, *, limit: Optional[int] = None) -> List[str]:
    """The entries of the given bibliographies containing `query`, sorted alphabetically, each once.

    With `limit`, stops scanning as soon as more than `limit` unique matches exist and returns the first `limit`
    of them alphabetically (the caller can pass limit + 1 to learn that the summary was cut short).
    """
    folded_query = fold_text(query)
    found: Dict[str, str] = {}  # folded entry text -> first occurrence's HTML
    for bibliography in bibliographies:
        for folded, entry in folded_entries(bibliography):
            if folded_query in folded and folded not in found:
                found[folded] = entry
                if limit is not None and len(found) > limit:
                    break
        if limit is not None and len(found) > limit:
            break
    ordered = [found[folded] for folded in sorted(found)]
    return ordered[:limit] if limit is not None else ordered
