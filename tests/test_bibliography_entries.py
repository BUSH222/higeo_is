"""The precomputed bibliography entry table: building it, keeping it in step, and searching it."""

import re

from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.orm import Session

from helper.cleanup.build_bibliography_entries import migrate
from helper.db import initialise_database as db
from helper.db.bibliography_entries import replace_person_entries
from helper.summary import folded_entries


def test_folded_entries_dedupes_and_folds():
    entries = folded_entries("<p>Ёлкин. Труд. 1900.</p><p>Ёлкин.  Труд. 1900.</p><p>Другая  работа.</p>")
    assert entries == [("елкин. труд. 1900.", "Ёлкин. Труд. 1900."), ("другая работа.", "Другая  работа.")]


def test_migrate_builds_entries_and_is_idempotent(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'entries.sqlite3'}")
    with engine.begin() as connection:
        connection.execute(
            text("CREATE TABLE person (id INTEGER PRIMARY KEY, surname TEXT, name TEXT, bibliography TEXT)")
        )
        connection.execute(
            text(
                "INSERT INTO person (id, surname, name, bibliography) VALUES "
                "(1, 'Первый', 'П', '<p>Работа о золоте.</p><p>Работа о угле.</p>'), "
                "(2, 'Второй', 'В', '<p>Ещё о золоте.</p>'), "
                "(3, 'Третий', 'Т', NULL)"
            )
        )
    try:
        report = migrate(engine)
        assert any("table created" in line for line in report)
        assert any("changed persons: 2" in line for line in report)
        assert any("rows inserted: 3" in line for line in report)

        with Session(engine) as session:
            rows = session.execute(
                select(
                    db.BibliographyEntry.person_id, db.BibliographyEntry.folded, db.BibliographyEntry.html
                ).order_by(db.BibliographyEntry.id)
            ).all()
        assert [(row[0], row[1]) for row in rows] == [
            (1, "работа о золоте."),
            (1, "работа о угле."),
            (2, "еще о золоте."),
        ]
        assert rows[0][2] == "Работа о золоте."

        report = migrate(engine)
        assert any("changed persons: 0" in line for line in report)
        assert any("rows inserted: 0" in line for line in report)
        assert any("trigram index: skipped" in line for line in report)

        # A stored bibliography changed outside the app: the dry run reports it and saves nothing.
        with engine.begin() as connection:
            connection.execute(text("UPDATE person SET bibliography = '<p>Золото и медь.</p>' WHERE id = 2"))
        report = migrate(engine, dry_run=True)
        assert any("changed persons: 1" in line for line in report)
        assert any("rows inserted: 1" in line for line in report)
        with Session(engine) as session:
            assert (
                session.execute(
                    select(db.BibliographyEntry.html).where(db.BibliographyEntry.person_id == 2)
                ).scalar_one()
                == "Ещё о золоте."
            )

        migrate(engine)
        with Session(engine) as session:
            assert (
                session.execute(
                    select(db.BibliographyEntry.html).where(db.BibliographyEntry.person_id == 2)
                ).scalar_one()
                == "Золото и медь."
            )
    finally:
        engine.dispose()


def test_migrate_dry_run_creates_nothing(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'dry.sqlite3'}")
    with engine.begin() as connection:
        connection.execute(
            text("CREATE TABLE person (id INTEGER PRIMARY KEY, surname TEXT, name TEXT, bibliography TEXT)")
        )
        connection.execute(
            text("INSERT INTO person (id, surname, name, bibliography) VALUES (1, 'П', 'И', '<p>Одна работа.</p>')")
        )
    try:
        report = migrate(engine, dry_run=True)
        assert any("table missing" in line for line in report)
        assert any("changed persons: 1" in line for line in report)
        assert not inspect(engine).has_table("bibliography_entry")
    finally:
        engine.dispose()


def test_saving_updating_and_deleting_a_person_keeps_the_entries_in_step(staff):
    response = staff.post(
        "/save?type=person",
        data={
            "surname": "СводкаЗапись",
            "name": "Тест",
            "bibliography": "<p>Работа первая о золоте.</p><p>Работа вторая о золоте.</p>",
            "csrf_token": staff.csrf_token,
        },
    )
    assert response.status_code == 200, response.text
    person_id = int(re.search(r"/view\?type=\w+&id=(\d+)", response.text).group(1))
    try:
        with Session(db.engine) as session:
            entries = (
                session.execute(
                    select(db.BibliographyEntry.folded)
                    .where(db.BibliographyEntry.person_id == person_id)
                    .order_by(db.BibliographyEntry.id)
                )
                .scalars()
                .all()
            )
        assert entries == ["работа первая о золоте.", "работа вторая о золоте."]

        found = staff.get("/search", params={"type": "person", "content": "золоте"}).json()
        assert any(row[2].startswith("СводкаЗапись") for row in found)
        summary = staff.get("/search_summary", params={"content": "золоте"}).text
        assert "Работа первая о золоте." in summary and "Работа вторая о золоте." in summary

        response = staff.post(
            "/save?type=person",
            data={
                "id": str(person_id),
                "surname": "СводкаЗапись",
                "name": "Тест",
                "bibliography": "<p>Новая работа о нефти.</p>",
                "csrf_token": staff.csrf_token,
            },
        )
        assert response.status_code == 200, response.text
        with Session(db.engine) as session:
            entries = (
                session.execute(select(db.BibliographyEntry.folded).where(db.BibliographyEntry.person_id == person_id))
                .scalars()
                .all()
            )
        assert entries == ["новая работа о нефти."]
    finally:
        deleted = staff.post(f"/delete?type=person&id={person_id}", data={"csrf_token": staff.csrf_token})
        assert deleted.status_code == 200

    with Session(db.engine) as session:
        assert (
            session.execute(select(db.BibliographyEntry).where(db.BibliographyEntry.person_id == person_id)).first()
            is None
        )
        assert session.execute(select(db.Person).where(db.Person.id == person_id)).first() is None


def test_replace_person_entries_handles_an_empty_bibliography():
    with Session(db.engine) as session:
        person = session.execute(select(db.Person).where(db.Person.surname == "Ёлкин")).scalar_one()
        replace_person_entries(session, person.id, None)
        entries = session.execute(
            select(db.BibliographyEntry).where(db.BibliographyEntry.person_id == person.id)
        ).first()
        assert entries is None
        session.rollback()
