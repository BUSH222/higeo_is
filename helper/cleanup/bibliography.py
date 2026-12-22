"""Standardize stored bibliography HTML into paragraphs with semantic inline markup only.

The input is the Word HTML saved over the years: Word's classes (MsoNormal), inline styles (font-size:8.0pt), spans,
divs, tables used as paragraph layout, <font>, headings used for ordinary entries, centred headings. The output is
one paragraph per publication entry:

    <p class="GIN">...</p>              a normal entry
    <p class="GIN text-center">...</p>  an entry or heading that was centred (usually "Труды <name>")

Kept inline markup: <i>, <b>, <u>, <sub>, <sup>, <cite>, <tt>, <s>, <small>, <a href="..."> (em -> i, strong -> b).
Everything else is dropped (span, font, img, o:p, ...), attributes other than href and the paragraph class too, and
whitespace is collapsed. Entities are decoded and re-escaped, <br> inside a paragraph becomes a space (a Word line
wrap in one entry), while loose text without paragraphs is split on <br> (one entry per line). Empty paragraphs are
dropped. The debris of the old conversions that stayed in the text itself is cleaned as well: lost `<span style=...>`
and `<a name=_Hlk...>` fragments, backslash-escaped apostrophes, Symbol-font characters, soft hyphens and other
invisible controls, stray '>' marks, and the U+02C2/U+02C3 elision marker is written as ASCII <…>. Link targets are
never changed. The result of running it again on its own output is unchanged.
"""

from __future__ import annotations

import html
import re
import unicodedata
from html.parser import HTMLParser
from typing import List, Optional, Tuple

from helper.cleanup.htmlcleaner import strip_document_wrapper

# Block elements: each one delimits paragraphs (nested blocks end their outer block's paragraph, so table cells and
# list items are paragraphs of their own).
BLOCK_TAGS = frozenset(
    {
        "p", "div", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "table", "thead", "tbody", "tfoot",
        "tr", "td", "th", "blockquote", "pre", "dl", "dt", "dd", "section", "article", "figure", "figcaption",
    }
)  # fmt: skip
# Inline tags kept inside a paragraph (em/strong are normalized to i/b).
INLINE_TAGS = frozenset({"a", "b", "i", "u", "sub", "sup", "cite", "tt", "s", "small"})
INLINE_ALIASES = {"em": "i", "strong": "b"}
# Tags whose content is not part of the text (the parser also skips their contents).
SKIP_CONTENT_TAGS = frozenset({"script", "style", "head", "title"})
CENTRED_STYLE = re.compile(r"text-align\s*:\s*center", re.IGNORECASE)
WHITESPACE = re.compile(r"\s+")

# Debris of the old Word/HTML conversions that ended up inside the visible text itself.
STYLE_REMNANT = re.compile(r"\s*style\s*=\s*[^<>]*?>", re.IGNORECASE)  # "и К style=...pt>о," from a lost "<span "
BOOKMARK_REMNANT = re.compile(r"_Hlk\d+>\s*")  # "_Hlk79579433>" from a lost "<a name="
ELISION_MARKER = re.compile(r"\u02c2\s*(?:\u2026|\.*)\s*\u02c3")  # the ˂…˃ / ˂˃ elision marker, made ASCII <…>
BACKSLASH_APOSTROPHE = re.compile(r"\\+(?=')")  # Aperiodic\'94, Qal\\\'at from escaped apostrophes
BACKSLASH_ELISION = re.compile(r"(?<=[A-Za-zА-Яа-яЁёÀ-ÿ])\\+(?=[A-Za-zА-Яа-яЁёÀ-ÿ])")  # l\Oural -> l'Oural
TRAILING_BACKSLASHES = re.compile(r"\\+(?=\s|$)")
STRAY_GT_AFTER_SPACE = re.compile(r"(?<=\s)>(?=[A-Za-zА-Яа-яЁёÀ-ÿ/\['])")
STRAY_GT_BEFORE_PUNCT = re.compile(r"(?<!<)(?<!…)(?<!\.)>(?=[.,;:!?])")
# Symbol-font characters (private-use code points, and the DEL code point used for the vacancy box) and their
# standard Unicode equivalents. "□" is the vacancy sign already used in the mineral formulas of the database.
SYMBOL_FONT_CHARS = {
    "\x7f": "□",
    "\u206f": "□",
    "\uf07f": "□",
    "\uf090": "□",
    "\uf09c": "□",
    "\uf0d7": "□",
    "\uf061": "α",
    "\uf02d": "-",
    "\uf020": " ",
}

Tokens = List[Tuple[str, str]]  # ("text", raw text) or ("tag", serialized tag)


def _clean_text_base(text: str) -> str:
    """The context-free part of clean_text: everything except the stray '>' rules that look at neighbours."""
    if not text:
        return text
    text = STYLE_REMNANT.sub("", text)  # "и К style=position:relative;top:-2.5pt>о," -> "и Ко,"
    text = BOOKMARK_REMNANT.sub("", text)  # "// _Hlk79579433>Проблемы" -> "// Проблемы"
    text = ELISION_MARKER.sub("<…>", text)  # ˂…˃ and ˂˃ -> <…>
    text = text.replace("\u02c2", "<").replace("\u02c3", ">")  # remaining comparison signs x˂0.5 -> x<0.5
    text = BACKSLASH_APOSTROPHE.sub("", text)  # Aperiodic\'94 -> Aperiodic'94
    text = BACKSLASH_ELISION.sub("'", text)  # l\Oural -> l'Oural, Kal\\\'met\\\'eva -> Kal'met'eva
    text = TRAILING_BACKSLASHES.sub("", text)  # "... URL\" -> "... URL"
    for symbol, replacement in SYMBOL_FONT_CHARS.items():
        text = text.replace(symbol, replacement)
    return "".join(
        char for char in text if not (unicodedata.category(char) in ("Cc", "Cf") and not char.isspace())
    )  # soft hyphens, zero-width and bidi marks, C1 controls


def _stray_gt(text: str) -> str:
    text = STRAY_GT_AFTER_SPACE.sub("", text)  # "... [Ред.] А.Д. >Архангельский" -> "... А.Д. Архангельский"
    return STRAY_GT_BEFORE_PUNCT.sub("", text)  # "1951>. С." -> "1951. С."


def clean_text(text: str) -> str:
    """Remove the debris of old Word/HTML conversions from visible text (never from tags or link targets)."""
    return _stray_gt(_clean_text_base(text))


def _is_centered(tag: str, attrs: List[Tuple[str, Optional[str]]]) -> bool:
    """Whether the block's attributes ask for centred text (Word writes align=center or style=text-align:center)."""
    if tag == "center":
        return True
    for name, value in attrs:
        value = (value or "").lower()
        if name == "align" and "center" in value:
            return True
        if name == "style" and CENTRED_STYLE.search(value):
            return True
        if name == "class" and ("text-center" in value.split() or value.strip("\\'\" ") == "center"):
            return True
    return False


def _opening_tag(tag: str, attrs: List[Tuple[str, Optional[str]]]) -> Optional[str]:
    """The serialized start tag of a kept inline element; a link keeps only its href (None: drop it)."""
    name = INLINE_ALIASES.get(tag, tag)
    if tag == "a":
        href = next((value.strip() for key, value in attrs if key == "href" and value and value.strip()), None)
        return f'<a href="{html.escape(href, quote=True)}">' if href else None
    return f"<{name}>"


def _remove_stray_gt(tokens: Tokens) -> Tokens:
    """Delete the stray '>' debris looking at the neighbours across inline tags, so "<i>...</i>&gt;," and a
    "&gt;URL" inside a link are judged by the whole visible text and not by the token they happen to sit in."""
    flat: List[str] = []
    places: List[Tuple[int, int]] = []
    for token_index, (kind, value) in enumerate(tokens):
        if kind == "text":
            for char_index, char in enumerate(value):
                flat.append(char)
                places.append((token_index, char_index))
    delete = {
        match.start()
        for pattern in (STRAY_GT_AFTER_SPACE, STRAY_GT_BEFORE_PUNCT)
        for match in pattern.finditer("".join(flat))
    }
    if not delete:
        return tokens
    chars = [list(value) if kind == "text" else None for kind, value in tokens]
    for position, (token_index, char_index) in enumerate(places):
        if position in delete:
            chars[token_index][char_index] = ""
    result: Tokens = []
    for (kind, value), pieces in zip(tokens, chars):
        if kind == "tag":
            result.append((kind, value))
        elif text := "".join(pieces):
            result.append(("text", text))
    return result


def _normalize_tokens(tokens: Tokens) -> Optional[str]:
    """Collapse whitespace, trim the ends, escape text; None if the paragraph has no visible text."""
    out: List[Tuple[str, str]] = []
    last_space = True  # a paragraph never starts with a space
    for kind, value in tokens:
        if kind == "tag":
            out.append((kind, value))
            continue
        text = WHITESPACE.sub(" ", _clean_text_base(value))
        if last_space and text.startswith(" "):
            text = text[1:]
        if not text:
            continue
        last_space = text.endswith(" ")
        out.append((kind, text))
    for index in range(len(out) - 1, -1, -1):  # trim the trailing space, also when a closing tag follows it
        kind, value = out[index]
        if kind != "text":
            continue
        trimmed = value.rstrip(" ")
        if trimmed:
            out[index] = ("text", trimmed)
            break
        out.pop(index)
    out = _remove_stray_gt(out)
    if not any(kind == "text" and value.strip() for kind, value in out):
        return None
    return "".join(value if kind == "tag" else html.escape(value, quote=False) for kind, value in out)


class _Standardizer(HTMLParser):
    """Rebuild a bibliography as a list of (centered, inner HTML) paragraphs."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.paragraphs: List[Tuple[bool, str]] = []
        self._blocks: List[Tuple[str, bool]] = []
        self._center_depth = 0
        self._skip: List[str] = []
        self._inline: List[str] = []
        self._tokens: Tokens = []
        self._open = False
        self._centered = False

    def _open_paragraph(self) -> None:
        if not self._open:
            self._open = True
            self._tokens = []
            self._centered = self._center_depth > 0 or any(centered for _, centered in self._blocks)

    def _flush(self) -> None:
        self._tokens.extend(("tag", f"</{tag}>") for tag in reversed(self._inline))
        self._inline = []
        if self._open:
            inner = _normalize_tokens(self._tokens)
            if inner is not None:
                self.paragraphs.append((self._centered, inner))
        self._tokens = []
        self._open = False
        self._centered = False

    def _text(self, data: str) -> None:
        if not data:
            return
        self._open_paragraph()
        if self._tokens and self._tokens[-1][0] == "text":
            self._tokens[-1] = ("text", self._tokens[-1][1] + data)
        else:
            self._tokens.append(("text", data))

    def _tag(self, markup: str) -> None:
        self._open_paragraph()
        self._tokens.append(("tag", markup))

    def handle_starttag(self, tag, attrs):
        if self._skip:
            if tag in SKIP_CONTENT_TAGS:
                self._skip.append(tag)
            return
        if tag in SKIP_CONTENT_TAGS:
            self._flush()
            self._skip.append(tag)
        elif tag in BLOCK_TAGS:
            self._flush()
            self._blocks.append((tag, _is_centered(tag, attrs)))
        elif tag == "center":
            self._center_depth += 1
            if self._open:
                self._centered = True
        elif tag == "br":
            if self._blocks:
                self._text(" ")
            else:
                self._flush()
        elif tag == "hr":
            self._flush()
        elif tag in INLINE_TAGS or tag in INLINE_ALIASES:
            opening = _opening_tag(tag, attrs)
            if opening:
                self._tag(opening)
                self._inline.append(tag)
        # any other tag (span, font, img, o:p, ...) is dropped, its text stays

    def handle_startendtag(self, tag, attrs):
        if self._skip:
            return
        if tag == "br":
            if self._blocks:
                self._text(" ")
            else:
                self._flush()
        elif tag in INLINE_TAGS or tag in INLINE_ALIASES:
            opening = _opening_tag(tag, attrs)
            if opening:
                name = INLINE_ALIASES.get(tag, tag)
                self._tag(opening + f"</{name}>")
        elif tag == "hr":
            self._flush()

    def handle_endtag(self, tag):
        if self._skip:
            if tag in self._skip:
                while self._skip and self._skip.pop() != tag:
                    pass
            return
        if tag in BLOCK_TAGS:
            self._flush()
            if tag in [block_tag for block_tag, _ in self._blocks]:
                while self._blocks and self._blocks.pop()[0] != tag:
                    pass
        elif tag == "center":
            if self._center_depth:
                self._center_depth -= 1
            if not self._blocks:
                self._flush()
        elif (tag in INLINE_TAGS or tag in INLINE_ALIASES) and tag in self._inline:
            while self._inline:
                open_tag = self._inline.pop()
                self._tag(f"</{INLINE_ALIASES.get(open_tag, open_tag)}>")
                if open_tag == tag:
                    break

    def handle_data(self, data):
        if not self._skip:
            self._text(data)

    def handle_entityref(self, name):
        if not self._skip:
            self._text(html.unescape(f"&{name};"))

    def handle_charref(self, name):
        if not self._skip:
            self._text(html.unescape(f"&#{name};"))

    def handle_comment(self, data):
        pass

    def handle_decl(self, decl):
        pass

    def handle_pi(self, data):
        pass

    def unknown_decl(self, data):
        pass


class _TextExtractor(HTMLParser):
    """Visible text for comparison: block boundaries and <br> separate words, entities are decoded."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: List[str] = []
        self._skip: List[str] = []

    def handle_starttag(self, tag, attrs):
        if self._skip:
            if tag in SKIP_CONTENT_TAGS:
                self._skip.append(tag)
        elif tag in SKIP_CONTENT_TAGS:
            self._skip.append(tag)
        elif tag in BLOCK_TAGS or tag in ("br", "center", "hr"):
            self.parts.append(" ")

    def handle_startendtag(self, tag, attrs):
        if not self._skip and (tag in BLOCK_TAGS or tag in ("br", "center", "hr")):
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if self._skip:
            if tag in self._skip:
                while self._skip and self._skip.pop() != tag:
                    pass
        elif tag in BLOCK_TAGS or tag in ("br", "center", "hr"):
            self.parts.append(" ")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def visible_text(fragment: Optional[str]) -> str:
    """The words a reader sees in a bibliography fragment, whitespace collapsed."""
    if not fragment:
        return ""
    parser = _TextExtractor()
    parser.feed(fragment)
    parser.close()
    return " ".join("".join(parser.parts).split())


def standardize_bibliography(bibliography: Optional[str]) -> Optional[str]:
    """Rebuild a stored bibliography as standardized `<p class="GIN">` paragraphs (None/empty stays as given)."""
    if not bibliography:
        return bibliography
    parser = _Standardizer()
    parser.feed(strip_document_wrapper(bibliography))
    parser.close()
    parser._flush()
    return "\n".join(
        f'<p class="{"GIN text-center" if centered else "GIN"}">{inner}</p>' for centered, inner in parser.paragraphs
    )
