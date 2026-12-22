"""The bibliography splitter and entry selection behind the search summary page."""

from helper.summary import bibliography_entries, plain_text, summary_entries


def test_blocks_are_separate_entries_with_their_markup():
    entries = bibliography_entries("<p>Берг Л.С. <i>Рец.</i> на книгу</p><p>Клишин В.И. Статья</p>")
    assert entries == ["Берг Л.С. <i>Рец.</i> на книгу", "Клишин В.И. Статья"]


def test_loose_text_splits_on_line_breaks_and_newlines():
    assert bibliography_entries("Первая статья<br>Вторая статья") == ["Первая статья", "Вторая статья"]
    assert bibliography_entries("Первая статья\nВторая статья") == ["Первая статья", "Вторая статья"]


def test_list_items_and_nested_blocks_are_entries():
    assert bibliography_entries("<ul><li>Одна</li><li>Две</li></ul>") == ["Одна", "Две"]
    assert bibliography_entries("<div><p>Одна</p><p>Две</p></div>") == ["Одна", "Две"]


def test_entities_stay_in_the_html_and_are_unescaped_for_matching():
    entries = bibliography_entries("<p>Труд&nbsp;о&nbsp;золоте &amp; серебре</p>")
    assert entries == ["Труд&nbsp;о&nbsp;золоте &amp; серебре"]
    assert plain_text(entries[0]) == "Труд о золоте & серебре"


def test_head_and_style_of_an_old_record_are_dropped():
    entries = bibliography_entries("<head><style>p{color:red}</style></head><p>Золото Урала</p>")
    assert entries == ["Золото Урала"]


def test_inline_markup_is_kept_as_stored():
    entries = bibliography_entries(
        "<p class=MsoNormal style='margin-left:34.0pt'><span style='font-size:8.0pt'>Мелкий текст</span> "
        "<i style='font-size:8.0pt'>Автор</i> <font size=2>ещё</font></p>"
    )
    assert entries == [
        "<span style='font-size:8.0pt'>Мелкий текст</span> "
        "<i style='font-size:8.0pt'>Автор</i> <font size=2>ещё</font>"
    ]


def test_links_are_kept_as_stored():
    entries = bibliography_entries(
        '<p><a href="https://example.org/x?a=1&b=2" target=_blank style="color:blue">URL</a></p>'
    )
    assert entries == ['<a href="https://example.org/x?a=1&b=2" target=_blank style="color:blue">URL</a>']
    assert bibliography_entries("<p><a name=top>Текст</a></p>") == ["<a name=top>Текст</a>"]


def test_markup_left_open_is_kept_as_stored():
    assert bibliography_entries("<p><i>Одна статья</p><p>Другая</p>") == ["<i>Одна статья", "Другая"]


def test_summary_is_sorted_matched_and_deduplicated():
    first = "<p>Вторая работа о золоте.</p><p>Первая работа о ЗОЛОТЕ.</p>"
    second = "<p>Первая работа о золоте.</p><p>Не по теме: уголь.</p>"
    assert summary_entries([first, second], "золот") == ["Вторая работа о золоте.", "Первая работа о ЗОЛОТЕ."]


def test_summary_limit_stops_collecting_and_returns_the_first_entries():
    bibliographies = [f"<p>Работа {number:04d} о золоте.</p>" for number in range(600)]
    entries = summary_entries(bibliographies, "золот", limit=500)
    assert len(entries) == 500
    assert entries == sorted(entries)
    assert entries[0] == "Работа 0000 о золоте."
    assert len(summary_entries(bibliographies, "золот", limit=501)) == 501


def test_yo_matches_e():
    assert summary_entries(["<p>Ёлкин П. Труд о золоте</p>"], "елки") == ["Ёлкин П. Труд о золоте"]


def test_whitespace_duplicates_collapse():
    assert summary_entries(["<p>Одна работа.</p>", "<p>Одна  работа. </p>"], "работа") == ["Одна работа."]


def test_empty_query_and_no_match():
    assert summary_entries(["<p>Одна работа.</p>"], "") == ["Одна работа."]
    assert summary_entries(["<p>Одна работа.</p>"], "уголь") == []
    assert summary_entries(["", None], "уголь") == []
