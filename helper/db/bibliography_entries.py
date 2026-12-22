"""Keeping the searchable bibliography entries in step with `Person.bibliography`."""

from __future__ import annotations

from typing import TYPE_CHECKING, Optional, cast

from sqlalchemy import delete

from helper.db.initialise_database import BibliographyEntry
from helper.summary import folded_entries

if TYPE_CHECKING:
    from sqlalchemy import Table
    from sqlalchemy.orm import Session

INSERT_CHUNK_ROWS = 200


def replace_person_entries(session: Session, person_id: int, bibliography: Optional[str]) -> None:
    """Replace the person's `bibliography_entry` rows with the entries of `bibliography` (same transaction)."""
    delete_person_entries(session, person_id)
    rows = [{"person_id": person_id, "folded": folded, "html": html} for folded, html in folded_entries(bibliography)]
    table = cast("Table", BibliographyEntry.__table__)
    for start in range(0, len(rows), INSERT_CHUNK_ROWS):
        session.execute(table.insert().values(rows[start : start + INSERT_CHUNK_ROWS]))


def delete_person_entries(session: Session, person_id: int) -> None:
    """Delete the person's `bibliography_entry` rows."""
    session.execute(delete(BibliographyEntry).where(BibliographyEntry.person_id == person_id))
