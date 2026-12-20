"""Standardize every stored bibliography into `<p class="GIN">` paragraphs (issue #85).

Old records still carry the Word HTML they were pasted from: MsoNormal paragraphs, spans with inline font sizes,
styles, layout tables, and so on. This rewrites each bibliography in the standard form produced by
`standardize_bibliography` (see helper/cleanup/bibliography.py): semantic inline markup only, one paragraph per
entry, centred headings marked `<p class="GIN text-center">`.

The script refuses to save anything if the visible text of any record would change: this is a formatting pass,
not an edit of the content. Running it again changes nothing.

    uv run python -m helper.cleanup.standardize_bibliographies [--dry-run]


!!!! REMOVE IN MAIN


"""

import argparse
import re

from sqlalchemy import Engine, text

from helper.cleanup.bibliography import clean_text, standardize_bibliography, visible_text

# Every tag the standard form allows: the two paragraph classes, the kept inline tags and a link with its href.
ALLOWED_TAG = re.compile(
    r'<p class="GIN(?: text-center)?">|</p>'
    r"|<(?:i|b|u|sub|sup|cite|tt|s|small)>|</(?:i|b|u|sub|sup|cite|tt|s|small)>"
    r'|<a href="[^"]*">|</a>'
)
TAG = re.compile(r"<[^>]*>")


def has_unexpected_markup(fragment: str) -> bool:
    """Whether the HTML still holds a tag outside the standard form (Word markup, styles, unknown tags)."""
    return any(not ALLOWED_TAG.fullmatch(tag) for tag in TAG.findall(fragment))


def migrate(engine: Engine, dry_run: bool = False) -> list[str]:
    """Standardize every non-empty bibliography; return the report (no change is saved on a text mismatch)."""
    with engine.begin() as conn:
        rows = conn.execute(
            text(
                "SELECT id, bibliography FROM person WHERE bibliography IS NOT NULL AND bibliography <> '' ORDER BY id"
            )
        ).all()
        updates = []
        mismatches = []
        leftover = []
        changed = 0
        for row in rows:
            new = standardize_bibliography(row.bibliography)
            if has_unexpected_markup(new or ""):
                leftover.append(row.id)
            if new == row.bibliography:
                continue
            changed += 1
            updates.append({"id": row.id, "bibliography": new})
            if " ".join(clean_text(visible_text(row.bibliography)).split()) != visible_text(new or ""):
                mismatches.append(row.id)
        report = [f"bibliographies: {len(rows)}; changed: {changed}; unchanged: {len(rows) - changed}"]
        report.append(
            f"rows with markup outside the standard form: {len(leftover)}" + (f" {leftover[:20]}" if leftover else "")
        )
        if mismatches:
            report.append(f"visible text would differ, nothing saved: {mismatches}")
            return report
        if updates and not dry_run:
            conn.execute(text("UPDATE person SET bibliography = :bibliography WHERE id = :id"), updates)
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
