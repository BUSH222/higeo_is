"""Standardizing stored bibliographies (helper.cleanup.bibliography and its cleanup script)."""

from sqlalchemy import create_engine, text

from helper.cleanup.bibliography import clean_text, standardize_bibliography, visible_text
from helper.cleanup.standardize_bibliographies import has_unexpected_markup, migrate


def test_word_paragraphs_become_gin_paragraphs():
    html = (
        "<div class=WordSection1>\n"
        "<p class=MsoNormalCxSpMiddle style='margin-left:34.0pt'><i><span style='font-size:8.0pt'>Иванов</span></i>"
        "<span style='font-size:8.0pt'> Труд о золоте.</span></p>"
        "<p class=MsoNormal>&nbsp;</p>\n"
    )
    assert standardize_bibliography(html) == '<p class="GIN"><i>Иванов</i> Труд о золоте.</p>'


def test_centred_headings_are_marked():
    html = (
        "<p class=MsoNormal align=center style='text-align:center'><b>Труды Иванова</b></p>"
        "<p class=GIN><i>Иванов</i> Труд.</p>"
        "<p><center><b>Труды Петрова</b></center></p>"
    )
    assert standardize_bibliography(html) == (
        '<p class="GIN text-center"><b>Труды Иванова</b></p>\n'
        '<p class="GIN"><i>Иванов</i> Труд.</p>\n'
        '<p class="GIN text-center"><b>Труды Петрова</b></p>'
    )


def test_br_is_a_space_inside_a_paragraph_and_a_separator_between_loose_lines():
    assert standardize_bibliography("<p>Иванов<br>Труд</p>") == '<p class="GIN">Иванов Труд</p>'
    assert standardize_bibliography("Иванов<br>Петров<br>Сидоров") == (
        '<p class="GIN">Иванов</p>\n<p class="GIN">Петров</p>\n<p class="GIN">Сидоров</p>'
    )


def test_inline_markup_is_normalized_and_presentational_tags_are_dropped():
    html = (
        "<p><em>Автор</em> <strong><font size=2>Труд</font></strong> <img src=x> "
        '<a target=_blank href="https://e.org/a?x=1&y=2">URL</a></p>'
    )
    assert standardize_bibliography(html) == (
        '<p class="GIN"><i>Автор</i> <b>Труд</b> <a href="https://e.org/a?x=1&amp;y=2">URL</a></p>'
    )


def test_entities_are_decoded_and_escaped():
    assert standardize_bibliography("<p>Труд&nbsp;о &amp; «золоте» &lt;1916&gt;</p>") == (
        '<p class="GIN">Труд о &amp; «золоте» &lt;1916&gt;</p>'
    )


def test_script_style_and_head_contents_are_dropped():
    html = "<head><style>p{color:red}</style></head><p>Труд</p><script>alert(1)</script>"
    assert standardize_bibliography(html) == '<p class="GIN">Труд</p>'


def test_tables_and_headings_are_flattened_and_entries_stay_separate():
    html = (
        "<table><tr><td><p class=MsoNormal>Запись в таблице.</p></td></tr></table>"
        "<h2><span style='font-size:8.0pt'>Запись-заголовок.</span></h2>"
    )
    assert standardize_bibliography(html) == (
        '<p class="GIN">Запись в таблице.</p>\n<p class="GIN">Запись-заголовок.</p>'
    )


def test_unclosed_inline_tag_is_closed_and_standardization_is_idempotent():
    standardized = standardize_bibliography("<p><i>Одна статья</p><p>Другая</p>")
    assert standardized == '<p class="GIN"><i>Одна статья</i></p>\n<p class="GIN">Другая</p>'
    assert standardize_bibliography(standardized) == standardized


def test_empty_and_none_pass_through():
    assert standardize_bibliography(None) is None
    assert standardize_bibliography("") == ""
    assert standardize_bibliography("<p>&nbsp;</p>") == ""


def test_visible_text_survives_literal_less_than_and_block_boundaries():
    old = "<p class=MsoNormal>Температур< земных недр.</p><p class=MsoNormal>Далее</p>"
    new = standardize_bibliography(old)
    assert visible_text(old) == visible_text(new) == "Температур< земных недр. Далее"


def test_old_word_html_debris_is_removed_from_text():
    assert clean_text("тип. Архипова и К style=position:relative;top:-2.5pt>о, 1881") == "тип. Архипова и Ко, 1881"
    assert clean_text("international. 2 style=position:relative;top:-2.5pt>me session") == "international. 2me session"
    assert clean_text("перспективы // _Hlk79579433>Проблемы климата") == "перспективы // Проблемы климата"
    assert clean_text("Aperiodic\\'94") == "Aperiodic'94"
    assert clean_text("versant occidental de l\\Oural") == "versant occidental de l'Oural"
    assert clean_text("(Qal\\\\\\'at sim\\\\\\'an)") == "(Qal'at sim'an)"
    assert clean_text("С. 79-80. URL\\\\") == "С. 79-80. URL"
    # stray '>' debris, but not comparisons, elision markers or ordinary angle brackets
    assert clean_text("советской геотектоники >// Бюлл. МОИП") == "советской геотектоники // Бюлл. МОИП"
    assert clean_text("А.Д. >Архангельский. Избр. тр.") == "А.Д. Архангельский. Избр. тр."
    assert clean_text("М.: Изд-во АН СССР, 1951>. С. 232-252") == "М.: Изд-во АН СССР, 1951. С. 232-252"
    assert clean_text("С. 388-392. >URL") == "С. 388-392. URL"
    assert clean_text("(М>8,2) и (1000>Т>400) и M > 6 и x < 270") == "(М>8,2) и (1000>Т>400) и M > 6 и x < 270"
    assert clean_text("Иванов, <> Петров; < > Сидоров") == "Иванов, <> Петров; < > Сидоров"


def test_invisible_and_symbol_font_characters_are_normalized():
    assert clean_text("Россий\u00adской империи") == "Российской империи"
    assert (
        clean_text("Изоитко В.М., \u200e Ревнивцев В.И.") == "Изоитко В.М.,  Ревнивцев В.И."
    )  # spaces collapsed later
    assert clean_text("ГЕОС. 2014 \u200b. 519 с.\u200b URL") == "ГЕОС. 2014 . 519 с. URL"
    assert clean_text("кристаллов \uf061-серы") == "кристаллов α-серы"
    assert clean_text("академия \uf02d\uf020первые пять лет") == "академия - первые пять лет"
    assert clean_text("Na2(\uf09c,Na,Mn)Zr и Na<sub>0.25</sub>\x7f<sub>0.75</sub>") == (
        "Na2(□,Na,Mn)Zr и Na<sub>0.25</sub>□<sub>0.75</sub>"
    )
    assert clean_text("Ba2{(Na,K,\uf07f)3} и Zr3\uf0d7Si25 и (x\u206f)") == "Ba2{(Na,K,□)3} и Zr3□Si25 и (x□)"


def test_elision_markers_become_ascii_angle_brackets():
    assert clean_text("Иванов, ˂…˃ Петров и др.") == "Иванов, <…> Петров и др."
    assert clean_text("Иванов, ˂˃ Петров") == "Иванов, <…> Петров"
    assert clean_text("Иванов, ˂...˃ Петров") == "Иванов, <…> Петров"
    assert clean_text("Иванов, ˂…> Петров") == "Иванов, <…> Петров"
    assert clean_text("(x˂0.5) и (М ˃6)") == "(x<0.5) и (М >6)"
    assert clean_text("˂Яншин А.Л.˃ и др.") == "<Яншин А.Л.> и др."


def test_debris_cleanup_keeps_inline_tags_and_link_targets():
    html = (
        '<p class="GIN"><i>Иванов А.А., &lt;...</i>&gt;, <i>Петров</i> и др. '
        'Труд // Журнал. 1951>. С. 1-2. <a href="http://example.org/˂?style=1">URL</a></p>'
    )
    assert standardize_bibliography(html) == (
        '<p class="GIN"><i>Иванов А.А., &lt;...</i>&gt;, <i>Петров</i> и др. '
        'Труд // Журнал. 1951. С. 1-2. <a href="http://example.org/˂?style=1">URL</a></p>'
    )
    assert standardize_bibliography("<p><i>автор</i> _Hlk123>название <i>труд</i></p>") == (
        '<p class="GIN"><i>автор</i> название <i>труд</i></p>'
    )


def test_unexpected_markup_is_reported():
    clean = '<p class="GIN"><i>Автор</i> Труд.</p>\n<p class="GIN text-center"><b>Труды</b></p>'
    assert not has_unexpected_markup(clean)
    assert has_unexpected_markup('<p class=MsoNormal style="margin:0">Труд</p>')
    assert has_unexpected_markup('<p class="GIN">Труд <span>текст</span></p>')


def test_migrate_updates_legacy_rows_and_is_idempotent(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'bibliographies.sqlite3'}")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE person (id INTEGER PRIMARY KEY, bibliography TEXT)"))
        conn.execute(
            text("INSERT INTO person (id, bibliography) VALUES (1, :bib), (2, NULL), (3, :clean)"),
            {
                "bib": "<p class=MsoNormal><span style='font-size:8.0pt'>Труд.</span></p>",
                "clean": '<p class="GIN">Труд.</p>',
            },
        )
    assert migrate(engine, dry_run=True)[0] == "bibliographies: 2; changed: 1; unchanged: 1"
    with engine.connect() as conn:
        assert conn.execute(text("SELECT bibliography FROM person WHERE id = 1")).scalar_one() == (
            "<p class=MsoNormal><span style='font-size:8.0pt'>Труд.</span></p>"
        )  # dry run changed nothing
    report = migrate(engine)
    assert report[0] == "bibliographies: 2; changed: 1; unchanged: 1"
    assert report[1] == "rows with markup outside the standard form: 0"
    with engine.connect() as conn:
        assert conn.execute(text("SELECT bibliography FROM person WHERE id = 1")).scalar_one() == (
            '<p class="GIN">Труд.</p>'
        )
        assert conn.execute(text("SELECT bibliography FROM person WHERE id = 2")).scalar_one() is None
    assert migrate(engine)[0] == "bibliographies: 2; changed: 0; unchanged: 2"
