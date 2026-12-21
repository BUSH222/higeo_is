"""Build the searchable bibliography entries table from the stored bibliographies.

Every entry of every person's bibliography is split and folded once and stored in `bibliography_entry`
(`helper.summary.folded_entries`), together with its stored HTML. The bibliography search and the search summary
read this table instead of scanning and re-folding `person.bibliography` on every request. On PostgreSQL the
script also installs the `pg_trgm` extension and the trigram GIN index on `folded` (the table is created and
filled before the index so that the index is built in one pass).

The script is idempotent: a person whose stored entries already match the bibliography is left alone and a second
run reports no changes. Run it after restoring an older dump or after editing `bibliography` outside the app.

    uv run python -m helper.cleanup.build_bibliography_entries [--dry-run]
"""

from __future__ import annotations

import argparse
from typing import TYPE_CHECKING, cast

from sqlalchemy import Engine, inspect, select, text
from sqlalchemy.orm import Session

from helper.db.bibliography_entries import replace_person_entries
from helper.db.initialise_database import BIBLIOGRAPHY_ENTRY_TRGM_INDEX, BibliographyEntry, Person
from helper.summary import folded_entries

if TYPE_CHECKING:
    from sqlalchemy import Table


def _index_exists(connection) -> bool:
    return (
        connection.execute(
            text("SELECT 1 FROM pg_indexes WHERE tablename = 'bibliography_entry' AND indexname = :name"),
            {"name": BIBLIOGRAPHY_ENTRY_TRGM_INDEX},
        ).first()
        is not None
    )


def migrate(engine: Engine, dry_run: bool = False) -> list[str]:
    """Build or repair `bibliography_entry` for every person; return the report (nothing is saved on a dry run)."""
    dialect = engine.dialect.name
    report: list[str] = []
    has_table = inspect(engine).has_table(BibliographyEntry.__tablename__)

    if not has_table and not dry_run:
        cast("Table", BibliographyEntry.__table__).create(engine)
        has_table = True
        report.append("bibliography_entry: table created")
    elif has_table:
        report.append("bibliography_entry: table already exists")
    else:
        report.append("bibliography_entry: table missing (dry run, would be created)")

    index_exists = False
    if dialect == "postgresql" and has_table:
        with engine.connect() as connection:
            index_exists = _index_exists(connection)

    with engine.connect() as connection:
        person_ids = [row[0] for row in connection.execute(select(Person.id).order_by(Person.id))]

    entries = changed_persons = inserted = removed = 0
    with Session(engine) as session:
        for person_id in person_ids:
            bibliography = session.execute(select(Person.bibliography).where(Person.id == person_id)).scalar_one()
            expected = folded_entries(bibliography)
            entries += len(expected)
            current: list[tuple[str, str]] = []
            if has_table:
                current = [
                    (row[0], row[1])
                    for row in session.execute(
                        select(BibliographyEntry.folded, BibliographyEntry.html)
                        .where(BibliographyEntry.person_id == person_id)
                        .order_by(BibliographyEntry.id)
                    ).all()
                ]
            if current == expected:
                continue
            changed_persons += 1
            removed += len(current)
            inserted += len(expected)
            if not dry_run:
                replace_person_entries(session, person_id, bibliography)
        if not dry_run:
            session.commit()

    report.append(f"persons: {len(person_ids)}; entries to store: {entries}")
    report.append(
        f"changed persons: {changed_persons}; rows removed: {removed}; rows inserted: {inserted}"
        + (" (dry run, nothing saved)" if dry_run else "")
    )

    if dialect != "postgresql":
        report.append("trigram index: skipped (PostgreSQL only)")
    elif dry_run:
        state = "present" if index_exists else "missing (would be created)"
        report.append(f"trigram index: {state}")
    else:
        with engine.begin() as connection:
            connection.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
            connection.execute(
                text(
                    f"CREATE INDEX IF NOT EXISTS {BIBLIOGRAPHY_ENTRY_TRGM_INDEX} "
                    "ON bibliography_entry USING gin (folded gin_trgm_ops)"
                )
            )
            connection.execute(text("ANALYZE bibliography_entry"))
        report.append(f"trigram index: {'already present' if index_exists else 'created'}")
    return report


def main():
    from helper.db.initialise_database import engine  # here, so that the tests can pass their own engine

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="Show what would change without saving anything.")
    args = parser.parse_args()
    print("\n".join(migrate(engine, dry_run=args.dry_run)))
    if args.dry_run:
        print("Dry run: nothing changed.")


if __name__ == "__main__":
    main()
