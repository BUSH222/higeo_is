"""The precomputed bibliography entry table: keeping it in step and searching it."""

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from helper.db import initialise_database as db
from helper.db.bibliography_entries import replace_person_entries
from helper.summary import folded_entries


def test_folded_entries_dedupes_and_folds():
    entries = folded_entries("<p>Ёлкин. Труд. 1900.</p><p>Ёлкин.  Труд. 1900.</p><p>Другая  работа.</p>")
    assert entries == [("елкин. труд. 1900.", "Ёлкин. Труд. 1900."), ("другая работа.", "Другая  работа.")]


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
