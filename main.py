from __future__ import annotations

import html
import math
import os
import re
import shutil
import threading
from collections import Counter
from datetime import date, datetime
from http import HTTPStatus
from pathlib import Path
from typing import Dict, List, NoReturn, Optional, Set, Tuple

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import and_, exists, func, inspect, select, tuple_
from sqlalchemy.orm import Session
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware
from typing_extensions import Annotated

from helper import (
    ACADEMIC_DEGREE_LISTS,
    CONNECTION_TYPE_MAPPING,
    FILE_FIELDS,
    MULTIPLE_CHOICE_FIELDS,
    N_,
    SECRET_KEY,
    TITLE_CONVERTER_NEW_EDIT,
)
from helper.cleanup.bibliography import standardize_bibliography
from helper.cleanup.htmlcleaner import clean_html
from helper.dates import DATE_FIELDS, EXAMPLES, INPUT_PATTERN, InvalidDate, parse_date_text
from helper.db.bibliography_entries import delete_person_entries, replace_person_entries
from helper.db.initialise_database import (
    BibliographyEntry,
    Document,
    DocumentAuthorship,
    FieldOfStudy,
    Organization,
    OrganizationMembership,
    Person,
    PersonEducation,
    PersonFieldOfStudy,
    byte_order,
    engine,
)
from helper.i18n import LANGUAGES, LocaleMiddleware, get_locale
from helper.i18n import gettext as _
from helper.login.auth import LoginRequired, require_login
from helper.login.csrf import verify_csrf_token
from helper.login.login import router as login_router
from helper.rate_limit import TokenBucketLimiter
from helper.search import NO_MATCH, fold_text, match_rank
from helper.templating import render

BASE_DIR = Path(__file__).resolve().parent
UPLOAD_DIR = "static/uploads"  # relative to the project, and stored in the database in this form
MAX_CONTENT_LENGTH = 32 * 1024 * 1024
# The labels of the date fields, for the message about a wrong date format.
DATE_LABELS = {"birth_date": N_("Дата рождения"), "death_date": N_("Дата смерти")}
# Search summary: at least 3 characters, at most 500 unique entries, 10 requests a minute per IP (burst 5).
SUMMARY_MIN_QUERY_LENGTH = 3
SUMMARY_MAX_ENTRIES = 500
SUMMARY_RATE_LIMIT = TokenBucketLimiter(10, 60, burst=5)
# At most this many summary searches run against the database at once; the rest wait in the worker threadpool.
SUMMARY_CONCURRENCY = 4
SUMMARY_SLOTS = threading.BoundedSemaphore(SUMMARY_CONCURRENCY)
# List pages: 30 requests a minute per IP.
LIST_RATE_LIMIT = TokenBucketLimiter(30, 60)

# The pages are HTML for people, so the generated API documentation is switched off.


def fold(column):
    """The SQL counterpart of fold_text, for comparing a column against a folded search string."""
    return func.replace(func.lower(column), "ё", "е")


def area_entries(area_of_study: Optional[str]) -> Set[str]:
    """The places of a person's comma separated area_of_study, folded: "Урал, юг США" -> {"урал", "юг сша"}.

    The geography list and the page of a region both match these whole entries, so their counts agree.
    """
    return {fold_text(place.strip()) for place in (area_of_study or "").split(",") if place.strip()}


app = FastAPI(title="HIGEO IS", docs_url=None, redoc_url=None, openapi_url=None)
# The middleware added last runs first: the session must be loaded before the locale is chosen.
app.add_middleware(LocaleMiddleware)
app.add_middleware(SessionMiddleware, secret_key=SECRET_KEY, same_site="lax", max_age=None)
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
app.include_router(login_router)


@app.exception_handler(LoginRequired)
def redirect_to_login(request: Request, exc: LoginRequired):
    return RedirectResponse(exc.login_url, status_code=302)


@app.exception_handler(StarletteHTTPException)
def http_error(request: Request, exc: StarletteHTTPException):
    """Answer errors with a small HTML page rather than with JSON."""
    try:
        phrase = HTTPStatus(exc.status_code).phrase
    except ValueError:
        phrase = "Error"
    detail = exc.detail if isinstance(exc.detail, str) and exc.detail != phrase else ""
    body = f"<!doctype html>\n<title>{exc.status_code} {phrase}</title>\n<h1>{exc.status_code} {phrase}</h1>\n"
    if detail:
        body += f"<p>{html.escape(detail)}</p>\n"
    body += f'<p><a href="javascript:history.back()">{_("Назад")}</a></p>\n'
    return HTMLResponse(body, status_code=exc.status_code, headers=exc.headers)


def abort(status_code: int) -> NoReturn:
    raise HTTPException(status_code)


def _client_ip(request: Request) -> str:
    """The visitor's IP (uvicorn takes it from X-Forwarded-For when it runs with --proxy-headers)."""
    return request.client.host if request.client and request.client.host else "unknown"


def _rate_limit(limiter: TokenBucketLimiter):
    """A route dependency that answers 429 (with Retry-After) when the limiter refuses this IP."""

    def dependency(request: Request) -> None:
        allowed, retry_after = limiter.allow(_client_ip(request))
        if not allowed:
            raise HTTPException(
                status_code=HTTPStatus.TOO_MANY_REQUESTS,
                detail=_("Слишком много запросов. Попробуйте позже."),
                headers={"Retry-After": str(max(1, math.ceil(retry_after)))},
            )

    return dependency


search_summary_limited = _rate_limit(SUMMARY_RATE_LIMIT)
list_pages_limited = _rate_limit(LIST_RATE_LIMIT)


def to_int(value) -> int:
    """Convert an id from the query string or a form, answering 404 if it is not a number."""
    try:
        return int(value)
    except (TypeError, ValueError):
        abort(404)


@app.get("/set_language/{lang_code}")
def set_language(request: Request, lang_code: str):
    if lang_code not in LANGUAGES:
        abort(404)
    request.session["lang"] = lang_code
    return RedirectResponse(request.headers.get("referer") or "/", status_code=302)


@app.get("/")
def index(request: Request):
    """
    Renders the 'Index' page.

    This route handles the display of the 'Index' page, which provides an overview of the
    information system. The page includes a brief description of the system's purpose and
    its main functionalities.

    Returns:
    - Renders the 'index.html' template.
    """
    return render(request, "index.html")


_person_count_cache: Optional[Tuple[date, int]] = None
_person_count_lock = threading.Lock()


def get_person_count() -> int:
    """The number of persons, counted in the database at most once per day and kept in memory."""
    global _person_count_cache
    today = date.today()
    with _person_count_lock:
        if _person_count_cache is None or _person_count_cache[0] != today:
            with Session(engine) as session:
                _person_count_cache = (today, session.execute(select(func.count(Person.id))).scalar_one())
        return _person_count_cache[1]


@app.get("/count_persons")
def count_persons():
    """Returns the number of persons in the system as JSON, e.g. {"count": 1734}. Cached for a day."""
    return {"count": get_person_count()}


@app.get("/about")
def about(request: Request):
    """
    Renders the 'About' page.

    This route handles the display of the 'About' page, which provides information about the
    information system. The page includes details about the  system's purpose, instructions for searching,
    publications about the system, and information about the software development and content support.

    Returns:
    - Renders the 'about.html' template.
    """
    return render(request, "about.html", person_count=f"{get_person_count()}")


def enrich_person_data(data: dict) -> dict:
    """Render the photo as an <img> and derive birth/death dates from the comments when they are missing."""
    # Photo rendering: handle localized key
    photo_key = "Photo" if get_locale() == "en" else "Фотография"
    if photo_key in data:
        photo_src = data[photo_key]
        alt_text = _(photo_key)
        data[photo_key] = f'<img src="{photo_src}" alt="{alt_text}" />'
    # Insert derived birth date from comments if missing (comments text is Russian; regex remains RU)
    comments_key = "Comments" if get_locale() == "en" else "Комментарии"
    fio_key = "Full name" if get_locale() == "en" else "Фамилия Имя Отчество"
    birth_key = "Birth date" if get_locale() == "en" else "Дата рождения"
    birth_place_key = "Birth place" if get_locale() == "en" else "Место рождения"
    death_key = "Death date" if get_locale() == "en" else "Дата смерти"

    if birth_key not in data and comments_key in data and data[comments_key]:
        match = re.search(r"Дата рождения:\s*([^\.\n]+)", data[comments_key])
        if match:
            birth_value = "<i>" + match.group(1).strip() + "</i>"
            if fio_key in data:
                items = list(data.items())
                idx = next(i for i, (k, _) in enumerate(items) if k == fio_key)
                items.insert(idx + 1, (birth_key, birth_value))
                data = dict(items)
            else:
                items = [(birth_key, birth_value), *list(data.items())]
                data = dict(items)
    if death_key not in data and comments_key in data and data[comments_key]:
        match = re.search(r"Дата смерти:\s*([^\.\n]+)", data[comments_key])
        if match:
            death_value = "<i>" + match.group(1).strip() + "</i>"
            keys_priority = [birth_place_key, birth_key, fio_key]
            items = list(data.items())
            insert_idx = 0
            for key in keys_priority:
                try:
                    idx = next(i for i, (k, _) in enumerate(items) if k == key)
                    insert_idx = idx + 1
                    break
                except StopIteration:
                    continue
            items.insert(insert_idx, (death_key, death_value))
            data = dict(items)
    return data


@app.get("/view")
def view(request: Request):
    """
    Universal view for organization, person, and document.

    This route handles the display of detailed information for an organization, person, or document
    based on the query parameters provided in the request. It expects 'type' and 'id' parameters
    in the request arguments.

    Query Parameters:
    - type (str): The type of object to view ('org', 'person', 'doc').
    - id (int): The ID of the object to view.

    Returns:
    - Renders the 'view.html' template with the data and page context if the object is found.
    - Aborts with a 404 status code if the 'type' is not one of the expected values or if the 'id' is missing.
    """
    if request.query_params.get("type") not in [
        "org",
        "person",
        "doc",
        "field_of_study",
        "geography",
    ] or not request.query_params.get("id"):
        abort(404)

    if request.query_params.get("type") == "geography":
        place = request.query_params.get("id")
        folded_place = fold_text(place.strip())
        # The SQL filter narrows it down to the fields containing the text; only whole entries count, so that
        # "США" does not also list the people of "Юг США" (who have a region of their own in the list).
        stmt = (
            select(Person)
            .filter(fold(Person.area_of_study).contains(folded_place, autoescape=True))
            .order_by(Person.surname, Person.name)
        )
        with Session(engine) as session:
            people = [person for person in session.scalars(stmt) if folded_place in area_entries(person.area_of_study)]
        # Localize keys for geography view
        if get_locale() == "en":
            data = {
                "Geographic region": place,
                "Related researchers": [
                    [
                        "person",
                        person.id,
                        (
                            f"{person.surname_en or person.surname} "
                            f"{person.name_en or person.name} "
                            f"{person.patronymic_en or person.patronymic or ''}"
                        ),
                    ]
                    for person in people
                ],
            }
            parameters = {"single": [], "multiple": ["Related researchers"]}
        else:
            data = {
                "Географический регион": place,
                "Связанные исследователи": [
                    ["person", person.id, f"{person.surname} {person.name} {person.patronymic or ''}"]
                    for person in people
                ],
            }
            parameters = {"single": [], "multiple": ["Связанные исследователи"]}

        page = {
            "heading": _("Географический регион: %(place)s", place=place),
            "title": _("Geographic region: %(place)s", place=place),
            "id": place,
            "type": "geography",
        }

        return render(request, "view.html", data=data, page=page, parameters=parameters)

    viewtype_to_object = {"org": Organization, "person": Person, "doc": Document, "field_of_study": FieldOfStudy}
    # Localize which keys are considered single vs multiple for layout
    if get_locale() == "en":
        parameters = {
            "single": ["Biography", "Bibliography"],
            "multiple": ["Related persons", "Related researchers", "Alumni"],
        }
    else:
        parameters = {
            "single": ["Биография", "Библиография"],
            "multiple": ["Связанные персоналии", "Связанные исследователи", "Выпускники"],
        }
    viewtype = request.query_params.get("type")
    viewid = to_int(request.query_params.get("id"))
    obj = viewtype_to_object[viewtype]
    stmt = select(obj).where(obj.id == viewid)
    with Session(engine) as session:
        obj_instance = session.execute(stmt).scalar_one_or_none()
        if obj_instance is None:
            abort(404)
        # Use localized value dictionaries
        data = obj_instance.values_en() if get_locale() == "en" else obj_instance.values_ru()
        last_updated = obj_instance.last_updated
    # Localized heading labels
    heading_map = {
        "org": _("Организация"),
        "person": _("Персоналия"),
        "doc": _("Документ"),
        "field_of_study": _("Область исследования"),
    }
    # Use the entity's own name as the page title (shown in search engine results)
    entity_name = None
    for name_key in ("Фамилия Имя Отчество", "Full name", "Название", "Name", "Title"):
        if data.get(name_key):
            entity_name = re.sub(r"<[^>]+>", "", str(data[name_key])).strip()
            break
    page = {
        "heading": heading_map[viewtype],
        "title": entity_name or _("View %(name)s", name=obj.__name__.lower()),
        "id": viewid,
        "type": viewtype,
    }
    data = enrich_person_data(data)
    return render(request, "view.html", data=data, page=page, parameters=parameters, last_updated=last_updated)


@app.get("/print")
def print_person(request: Request):
    """Plain, unstyled printable version of a person page (no biography or bibliography)."""
    viewid = to_int(request.query_params.get("id"))
    if request.query_params.get("type") != "person" or not viewid:
        abort(404)
    with Session(engine) as session:
        person = session.execute(select(Person).where(Person.id == viewid)).scalar_one_or_none()
        if person is None:
            abort(404)
        data = person.values_en() if get_locale() == "en" else person.values_ru()
    skipped = ("Biography", "Bibliography") if get_locale() == "en" else ("Биография", "Библиография")
    for key in skipped:
        data.pop(key, None)
    data = enrich_person_data(data)
    photo_key = "Photo" if get_locale() == "en" else "Фотография"
    photo = data.pop(photo_key, None)
    return render(request, "print.html", data=data, photo=photo, title=_("Персоналия"))


@app.get("/search")
def search(request: Request):
    page = {"heading": _("Поиск"), "title": _("Search")}
    # Choose localized name columns for person searches
    use_en = str(get_locale()) == "en"
    first_col = Person.name_en if use_en else Person.name
    last_col = Person.surname_en if use_en else Person.surname
    patr_col = Person.patronymic_en if use_en else Person.patronymic
    if len(request.query_params) == 0 or not request.query_params.get("type"):
        return render(request, "search.html", page=page)

    # Quicksearch: /search?type=person&quicksearch=quicksearch&fullName=...
    if request.query_params.get("quicksearch") and request.query_params.get("type") == "person":
        query = request.query_params.get("fullName")
        where_stmt = []
        if query is None:
            return RedirectResponse("/search", status_code=302)
        else:
            parts = query.split()
            if len(parts) == 1:
                where_stmt.append(fold(last_col).startswith(fold_text(parts[0])))
            elif len(parts) == 2:
                where_stmt.append((fold(last_col) == fold_text(parts[0])) & (fold(first_col) == fold_text(parts[1])))
            elif len(parts) == 3:
                where_stmt.append(
                    (fold(last_col) == fold_text(parts[0]))
                    & (fold(first_col) == fold_text(parts[1]))
                    & (fold(patr_col) == fold_text(parts[2]))
                )

        final_where = and_(*where_stmt) if where_stmt else True
        stmt = (
            select(Person.id, last_col, first_col, patr_col)
            .where(final_where)
            .order_by(byte_order(last_col), byte_order(first_col))
        )

        results = []
        with Session(engine) as session:
            for row in session.execute(stmt):
                # row: (id, surname, name, patronymic)
                display = " ".join(filter(None, (row[1], row[2], row[3])))
                results.append(["person", row[0], display])
        return render(request, "search.html", page=page, results=results)

    # Content search (bibliography substring) — return compact JSON
    elif request.query_params.get("content"):
        content = request.query_params.get("content")
        stmt = (
            select(Person.id, Person.surname, Person.name, Person.patronymic)
            .where(
                exists(
                    select(1).where(
                        BibliographyEntry.person_id == Person.id,
                        BibliographyEntry.folded.contains(fold_text(content), autoescape=True),
                    )
                )
            )
            .order_by(byte_order(Person.surname), byte_order(Person.name))
        )
        results = []
        with Session(engine) as session:
            for row in session.execute(stmt):
                display = " ".join(filter(None, (row[1], row[2], row[3])))
                results.append(["person", row[0], display])
        return results

    # Person attribute search — return compact JSON
    elif request.query_params.get("type") == "person":
        where_stmt = []
        if len(set(request.query_params.keys()).intersection({"firstName", "lastName", "patronymic"})) == 0:
            query = request.query_params.get("fullName")
            if query is not None:
                parts = query.split()
                if len(parts) == 1:
                    where_stmt.append(fold(last_col).startswith(fold_text(parts[0])))
                elif len(parts) == 2:
                    where_stmt.append(
                        (fold(last_col) == fold_text(parts[0])) & (fold(first_col) == fold_text(parts[1]))
                    )
                elif len(parts) == 3:
                    where_stmt.append(
                        (fold(last_col) == fold_text(parts[0]))
                        & (fold(first_col) == fold_text(parts[1]))
                        & (fold(patr_col) == fold_text(parts[2]))
                    )
        else:
            firstname = request.query_params.get("firstName")
            lastname = request.query_params.get("lastName")
            patronymic = request.query_params.get("patronymic")
            if firstname:
                where_stmt.append(fold(first_col).startswith(fold_text(firstname)))
            if lastname:
                where_stmt.append(fold(last_col).startswith(fold_text(lastname)))
            if patronymic:
                where_stmt.append(fold(patr_col).startswith(fold_text(patronymic)))

        year_query = request.query_params.get("birthYear")
        if year_query is not None:
            where_stmt.append(func.substr(Person.birth_date, 1, 4) == f"{to_int(year_query):04d}")

        final_where = and_(*where_stmt) if where_stmt else True
        stmt = (
            select(Person.id, last_col, first_col, patr_col)
            .where(final_where)
            .order_by(byte_order(last_col), byte_order(first_col))
        )

        results = []
        with Session(engine) as session:
            for row in session.execute(stmt):
                display = " ".join(filter(None, (row[1], row[2], row[3])))
                results.append(["person", row[0], display])
        return results

    # Name-only search for org/doc/field_of_study — already compact (id, name). The query may begin at any
    # word of the name ("мгу" finds "... университет (МГУ)"); the tables are small, so the matching is in Python.
    elif request.query_params.get("type") in ["org", "doc", "field_of_study"]:
        obj_type = request.query_params.get("type")
        obj = {"org": Organization, "doc": Document, "field_of_study": FieldOfStudy}[obj_type]
        query = (request.query_params.get("name") or "").strip()
        stmt = select(obj.id, obj.name).order_by(byte_order(func.lower(obj.name)))
        with Session(engine) as session:
            rows = session.execute(stmt).all()
        if query:
            # Whole-word matches first, then word prefixes; the alphabetical order is kept inside each group.
            ranked = [(match_rank(row[1], query), row) for row in rows]
            rows = [row for rank, row in sorted(ranked, key=lambda pair: pair[0]) if rank != NO_MATCH]
        return [[obj_type, row[0], row[1]] for row in rows]

    else:
        abort(404)


def _summary_entries(query: str, limit: int) -> List[str]:
    """The first `limit` unique entry HTML fragments containing `query`, sorted by folded plain text.

    Reads the precomputed `bibliography_entry.folded` column, so neither the stored HTML is split and folded per
    request nor the whole matching bibliographies are fetched. Rows are ordered by folded text (code point order),
    then person and entry id, so the HTML kept for duplicate entries is the one a scan in person order would pick.
    A batch covers the ordinary case; if a run of identical entries fills it, the next batch continues after the
    last row with a keyset condition.
    """
    folded_query = fold_text(query)
    batch_size = max(2 * limit, limit + 1)
    entries: List[str] = []
    seen: Set[str] = set()
    last: Optional[Tuple[str, int, int]] = None
    with Session(engine) as session:
        while len(entries) < limit:
            stmt = (
                select(
                    BibliographyEntry.folded,
                    BibliographyEntry.html,
                    BibliographyEntry.person_id,
                    BibliographyEntry.id,
                )
                .where(BibliographyEntry.folded.contains(folded_query, autoescape=True))
                .order_by(
                    byte_order(BibliographyEntry.folded),
                    BibliographyEntry.person_id,
                    BibliographyEntry.id,
                )
                .limit(batch_size)
            )
            if last is not None:
                stmt = stmt.where(
                    tuple_(
                        byte_order(BibliographyEntry.folded),
                        BibliographyEntry.person_id,
                        BibliographyEntry.id,
                    )
                    > last
                )
            rows = session.execute(stmt).all()
            if not rows:
                break
            for folded, entry_html, _person_id, _entry_id in rows:
                if folded in seen:
                    continue
                seen.add(folded)
                entries.append(entry_html)
                if len(entries) >= limit:
                    break
            last = (rows[-1][0], rows[-1][2], rows[-1][3])
    return entries


@app.get("/search_summary", dependencies=[Depends(search_summary_limited)])
def search_summary(request: Request):
    """
    Renders the summary of a bibliography search: every matching entry of the persons found, sorted alphabetically.

    The same query and the same filter as the bibliography search (/search?content=) pick the persons, so the
    page holds exactly the publications behind the search results. A blank query redirects to the search page.

    Query Parameters:
    - content (str): The search string.

    Returns:
    - Renders search_summary.html with the matching entries as HTML fragments.
    """
    query = (request.query_params.get("content") or "").strip()
    if not query:
        return RedirectResponse("/search", status_code=302)
    heading = _("Сводка по поиску - %(query)s", query=query)
    page = {"heading": heading, "title": heading}
    if len(query) < SUMMARY_MIN_QUERY_LENGTH:
        message = _("Запрос должен содержать не менее %(count)s символов.", count=SUMMARY_MIN_QUERY_LENGTH)
        return render(request, "search_summary.html", page=page, entries=[], message=message)
    with SUMMARY_SLOTS:
        entries = _summary_entries(query, SUMMARY_MAX_ENTRIES + 1)
    truncated = len(entries) > SUMMARY_MAX_ENTRIES
    if truncated:
        entries = entries[:SUMMARY_MAX_ENTRIES]
    return render(request, "search_summary.html", page=page, entries=entries, truncated=truncated)


@app.get("/list", dependencies=[Depends(list_pages_limited)])
def list_view(request: Request):
    """
    Renders a list view for organizations, persons, documents, or fields of study.
    This route provides a list of all items of the specified type without pagination.
    It supports sorting to display results in a consistent order.
    Query Parameters:
    - type (str): The type of objects to list ('org', 'person', 'doc', 'field_of_study')
    - sort (str): Field to sort by (default depends on object type)
    Returns:
    - Renders the 'list.html' template with the results
    - Aborts with a 404 status code if the type parameter is invalid
    """
    if request.query_params.get("type") not in ["org", "person", "doc", "field_of_study"]:
        abort(404)

    obj_type = request.query_params.get("type")

    obj_map = {"org": Organization, "person": Person, "doc": Document, "field_of_study": FieldOfStudy}

    obj = obj_map[obj_type]

    heading_map = {
        "org": _("Организации"),
        "person": _("Персоналии"),
        "doc": _("Документы"),
        "field_of_study": _("Области исследования на основе ГРНТИ"),
    }

    # Determine default sort field based on object type
    if obj_type == "person":
        sort_field = request.query_params.get("sort", "surname")
        if sort_field == "surname":
            # Only select the necessary columns
            stmt = select(Person.id, Person.surname, Person.name, Person.patronymic).order_by(
                byte_order(Person.surname), byte_order(Person.name)
            )
        elif sort_field in Person.__table__.columns:
            stmt = select(Person.id, Person.surname, Person.name, Person.patronymic).order_by(
                getattr(Person, sort_field)
            )
        else:
            abort(404)
    else:
        sort_field = request.query_params.get("sort", "name")
        if sort_field not in obj.__table__.columns:
            abort(404)
        stmt = select(obj.id, obj.name).order_by(byte_order(func.lower(getattr(obj, sort_field))))

    results = []
    with Session(engine) as session:
        data = session.execute(stmt)
        for row in data:
            if obj_type == "person":
                # row: (id, surname, name, patronymic)
                person_str = " ".join(filter(None, (row[1], row[2], row[3])))
                results.append([obj_type, row[0], person_str])
            else:
                results.append([obj_type, row[0], row[1]])

    page_info = {"heading": heading_map[obj_type], "title": heading_map[obj_type], "type": obj_type}

    return render(request, "list.html", results=results, page=page_info, result_use_pagination=True)


@app.get("/list_custom", dependencies=[Depends(list_pages_limited)])
def list_view_custom(request: Request):
    obj_type = request.query_params.get("type")
    if obj_type != "geography" and obj_type not in ACADEMIC_DEGREE_LISTS:
        abort(404)

    if obj_type == "geography":
        # area_of_study holds a comma separated list of places: count how many people worked in each, matching
        # whole entries as the page of a region does (ignoring case and ё, each person once).
        stmt = select(Person.area_of_study).where(Person.area_of_study.is_not(None))
        with Session(engine) as session:
            fields = session.scalars(stmt).all()
        people = Counter(entry for field in fields for entry in area_entries(field))
        spellings: Dict[str, Counter] = {}  # entry -> how often each spelling of it is used
        for field in fields:
            for place in field.split(","):
                if place.strip():
                    spellings.setdefault(fold_text(place.strip()), Counter())[place.strip()] += 1
        most_common = sorted(people.items(), key=lambda item: (-item[1], item[0]))[:100]
        page_info = {
            "heading": _("Районы работ (число исследователей)"),
            "title": _("Районы работ (число исследователей)"),
        }
        results = []
        for entry, count in most_common:
            # shown in its most common spelling; on a tie the first in code point order, i.e. the capitalised one
            name = min(spellings[entry], key=lambda spelling: (-spellings[entry][spelling], spelling))
            results.append(["geography", name, f"{name} - ({count})"])
        use_pagination = False
    else:
        # DB filter value (must match the stored value exactly); the label is translated for display
        degree_db = ACADEMIC_DEGREE_LISTS[obj_type]
        query = select(Person).filter(Person.academic_degree == degree_db).order_by(byte_order(Person.surname))
        with Session(engine) as session:
            result = session.execute(query)
            results = [["person", person[0].id, str(person[0])] for person in result.fetchall()]
        degree_label = _(degree_db)
        page_info = {
            "heading": _("Список академических степеней - %(degree)s", degree=degree_label),
            "title": _("Список академических степеней - %(degree)s", degree=degree_label),
        }
        use_pagination = True
    return render(request, "list.html", results=results, page=page_info, result_use_pagination=use_pagination)


@app.get("/new", dependencies=[Depends(require_login)])
def new(request: Request):
    """
    Renders the 'New' page for creating a new organization, person, or document.

    This route handles the display of the 'New' page, which allows users to create a new entry
    for an organization, person, document, or field of study based on the query parameters provided in the request.
    It expects a 'type' parameter in the request arguments.

    Query Parameters:
    - type (str): The type of object to create ('org', 'person', 'doc', 'field_of_study').

    Returns:
    - Renders the 'new.html' template with the necessary data for creating the specified object type.
    - Aborts with a 501 status code if the 'type' parameter is missing or invalid.
    """
    if len(request.query_params) != 1 or not request.query_params.get("type"):
        abort(501)
    obj_type = request.query_params.get("type")
    obj_dict = {"org": Organization, "person": Person, "doc": Document, "field_of_study": FieldOfStudy}
    if obj_type not in obj_dict:
        abort(404)
    page = {
        "heading": f"New {TITLE_CONVERTER_NEW_EDIT[obj_type]}",
        "title": f"New {TITLE_CONVERTER_NEW_EDIT[obj_type]}",
    }
    obj = obj_dict[obj_type]

    mapper = inspect(obj)
    data_fin = {}
    for column in mapper.attrs:
        if column.key not in [
            "organizations",
            "documents",
            "members",
            "authors",
            "field_of_study",
            "education",
            "alumni",
        ] and column.key not in ("id", "last_updated"):
            data_fin[column.key] = ""
    data2 = {}
    if obj_type == "person":
        data2 = {"doc": [], "org": [], "field_of_study": [], "education": []}
    elif obj_type == "doc":
        data2 = {"person": []}
    elif obj_type == "org":
        data2 = {"person": [], "alumni": []}

    return render(
        request,
        "new.html",
        page=page,
        data1=data_fin,
        data2=data2,
        obj_type=obj_type,
        file=FILE_FIELDS,
        multiple_choice=MULTIPLE_CHOICE_FIELDS,
        connection_types=CONNECTION_TYPE_MAPPING,
        date_fields=DATE_FIELDS,
        date_pattern=INPUT_PATTERN,
    )


@app.get("/edit", dependencies=[Depends(require_login)])
def edit(request: Request):
    """
    Renders the 'Edit' page for editing an existing organization, person, or document.
    Admin only

    This route handles the display of the 'Edit' page, which allows users to edit an existing entry
    for an organization, person, or document based on the query parameters provided in the request.
    It expects 'type' and 'id' parameters in the request arguments.

    Query Parameters:
    - type (str): The type of object to edit ('org', 'person', 'doc').
    - id (int): The ID of the object to edit.

    Returns:
    - Renders the 'new.html' template with the necessary data for editing the specified object type.
    - Aborts with a 501 status code if the 'type' or 'id' parameter is missing or invalid.
    """
    page = {"heading": "Edit document", "title": "Edit document"}
    if len(request.query_params) != 2 or not request.query_params.get("type") or not request.query_params.get("id"):
        abort(501)
    obj_type = request.query_params.get("type")
    obj_id = to_int(request.query_params.get("id"))
    obj_dict = {"org": Organization, "person": Person, "doc": Document, "field_of_study": FieldOfStudy}
    if obj_type not in obj_dict:
        abort(404)
    page = {
        "heading": f"Edit {TITLE_CONVERTER_NEW_EDIT[obj_type]}",
        "title": f"Edit {TITLE_CONVERTER_NEW_EDIT[obj_type]}",
    }
    obj = obj_dict[obj_type]

    stmt = select(obj).where(obj.id == obj_id)
    with Session(engine) as session:
        data = session.execute(stmt).scalar_one_or_none()
        if data is None:
            abort(404)
        mapper = inspect(obj)
        data_fin = {}
        for column in mapper.attrs:
            if not isinstance(getattr(data, column.key), list):
                data_fin[column.key] = getattr(data, column.key)
        last_updated = data_fin.pop("last_updated", None)
    data_fin2 = {}
    for k, v in data_fin.items():
        if isinstance(v, list):
            continue
        elif v is None:
            data_fin2[k] = ""
        else:
            data_fin2[k] = str(v)

    data2 = {}
    with Session(engine) as session:
        obj_real = session.query(obj).filter(obj.id == obj_id).one_or_none()
        if obj_real is None:
            abort(404)
        if obj_type == "person":
            data2 = {"org": [], "doc": [], "field_of_study": [], "education": []}
            for doc_authorship in obj_real.documents:  # doc_authorship is DocumentAuthorship
                doc = doc_authorship.document
                data2["doc"].append({"type": "doc", "id": doc.id, "name": doc.name})
            for org_membership in obj_real.organizations:
                org = org_membership.organization
                data2["org"].append({"type": "org", "id": org.id, "name": org.name})
            for field_relationship in obj_real.field_of_study:
                field = field_relationship.field_of_study
                data2["field_of_study"].append({"type": "field_of_study", "id": field.id, "name": field.name})
            for person_education in obj_real.education:
                org = person_education.organization
                data2["education"].append({"type": "org", "id": org.id, "name": org.name})
        elif obj_type == "org":
            data2 = {"person": [], "alumni": []}
            for obj_person in obj_real.members:
                person = obj_person.person
                data2["person"].append({"type": "person", "id": person.id, "name": str(person)})
            for person_education in obj_real.alumni:
                person = person_education.person
                data2["alumni"].append({"type": "person", "id": person.id, "name": str(person)})
        elif obj_type == "doc":
            data2 = {"person": []}
            for obj_person in obj_real.authors:
                person = obj_person.person
                data2["person"].append({"type": "person", "id": person.id, "name": str(person)})

    return render(
        request,
        "new.html",
        page=page,
        data1=data_fin2,
        data2=data2,
        obj_type=obj_type,
        last_updated=last_updated,
        multiple_choice=MULTIPLE_CHOICE_FIELDS,
        file=FILE_FIELDS,
        connection_types=CONNECTION_TYPE_MAPPING,
        date_fields=DATE_FIELDS,
        date_pattern=INPUT_PATTERN,
    )


@app.post("/save", dependencies=[Depends(require_login)])
async def save(request: Request):
    """
    Saves a new or edited organization, person, or document.

    This route handles the saving of a new or edited entry for an organization, person, or document
    based on the form data provided in the request. It expects a 'type' parameter in the request arguments
    and form data in the request body.

    Query Parameters:
    - type (str): The type of object to save ('org', 'person', 'doc').

    Form Data:
    - Various fields corresponding to the attributes of the specified object type.
    - connection (list): A list of connections to other objects.

    Returns:
    - Renders the 'redirect.html' template to redirect to the search page after saving. [TO BE REMOVED]
    """
    obj_type = request.query_params.get("type")
    if obj_type not in ["org", "person", "doc", "field_of_study"]:
        abort(404)
    if int(request.headers.get("content-length") or 0) > MAX_CONTENT_LENGTH:
        abort(413)
    # Uploaded files are only readable while the form is open, so the saving happens inside this block.
    # It runs in a worker thread, because the database calls block.
    async with request.form(max_fields=100_000, max_part_size=MAX_CONTENT_LENGTH) as form:
        csrf_token = form.get("csrf_token")
        verify_csrf_token(request, csrf_token if isinstance(csrf_token, str) else "")
        formdata, uploads = {}, {}
        for key, value in form.multi_items():
            if isinstance(value, UploadFile):
                if value.filename:  # a file input that was left empty is not an upload
                    uploads.setdefault(key, value)
            elif key not in ("connection", "csrf_token") and key not in FILE_FIELDS:
                formdata.setdefault(key, value)
        for key in DATE_FIELDS:
            value = formdata.get(key)
            if value:
                try:
                    formdata[key] = parse_date_text(value)
                except InvalidDate:
                    raise HTTPException(
                        HTTPStatus.UNPROCESSABLE_ENTITY,
                        detail=_(
                            "%(field)s: неверный формат «%(value)s». Допустимо: %(examples)s. "
                            "Приблизительные даты пишите в поле comment.",
                            field=_(DATE_LABELS[key]),
                            value=value,
                            examples=EXAMPLES,
                        ),
                    ) from None
        connections = [value for value in form.getlist("connection") if isinstance(value, str)]
        obj_id = await run_in_threadpool(save_object, obj_type, formdata, uploads, connections)
    return render(request, "redirect.html", url=f"/view?type={obj_type}&id={obj_id}")


def save_object(obj_type: str, formdata: dict, uploads: Dict[str, UploadFile], connections: List[str]) -> int:
    """Create or update an object and replace its connections. Returns the id of the object."""
    obj = {"org": Organization, "person": Person, "doc": Document, "field_of_study": FieldOfStudy}[obj_type]
    formdata = {key: (value if value not in ("", "None") else None) for key, value in formdata.items()}
    formdata.pop("last_updated", None)  # set by the server, never by the form
    os.makedirs(BASE_DIR / UPLOAD_DIR, exist_ok=True)
    for key, upload in uploads.items():
        # basename: the name comes from the browser and must not be able to point outside the upload folder
        upload_path = f"{UPLOAD_DIR}/[{datetime.now()!s}]{os.path.basename(upload.filename or '')}"
        with open(BASE_DIR / upload_path, "wb") as destination:
            shutil.copyfileobj(upload.file, destination)
        formdata[key] = upload_path
    if "bibliography" in formdata:
        formdata["bibliography"] = standardize_bibliography(formdata["bibliography"])
    if "biography" in formdata:
        formdata["biography"] = clean_html(formdata["biography"])
    if formdata.get("id"):
        obj_id = to_int(formdata.pop("id"))
        stmt = select(obj).where(obj.id == obj_id)
        with Session(engine) as session:
            data = session.execute(stmt).scalar_one_or_none()
            if data is None:
                abort(404)
            old_files = [getattr(data, key) for key in FILE_FIELDS if key in formdata and getattr(data, key)]
            for key, value in formdata.items():
                setattr(data, key, value)
            data.last_updated = datetime.now()  # also when only the connections change
            if obj is Person:
                replace_person_entries(session, obj_id, data.bibliography)
            session.commit()
        for old_file in old_files:
            (BASE_DIR / old_file).unlink(missing_ok=True)
    else:
        formdata.pop("id", None)
        data = obj(**formdata)
        with Session(engine) as session:
            session.add(data)
            session.flush()
            obj_id = data.id
            if obj is Person:
                replace_person_entries(session, obj_id, data.bibliography)
            session.commit()

    with Session(engine) as session:
        if obj_type == "person":
            session.query(DocumentAuthorship).filter(DocumentAuthorship.person_id == obj_id).delete()
            session.query(OrganizationMembership).filter(OrganizationMembership.person_id == obj_id).delete()
            session.query(PersonFieldOfStudy).filter(PersonFieldOfStudy.person_id == obj_id).delete()
            session.query(PersonEducation).filter(PersonEducation.person_id == obj_id).delete()
        elif obj_type == "org":
            session.query(OrganizationMembership).filter(OrganizationMembership.organization_id == obj_id).delete()
            session.query(PersonEducation).filter(PersonEducation.organization_id == obj_id).delete()
        elif obj_type == "doc":
            session.query(DocumentAuthorship).filter(DocumentAuthorship.document_id == obj_id).delete()
        session.commit()

        for connection in connections:
            connection_parts = connection.split(":")
            connection_type = connection_parts[0]
            connection_id = to_int(connection_parts[1] if len(connection_parts) > 1 else None)
            connection_category = connection_parts[2] if len(connection_parts) > 2 else None
            if obj == Person:
                if connection_type == "doc":
                    session.add(DocumentAuthorship(document_id=connection_id, person_id=obj_id))
                    session.commit()
                elif connection_type == "org":
                    if connection_category == "education":
                        # This is an education relationship
                        session.add(PersonEducation(organization_id=connection_id, person_id=obj_id))
                        session.commit()
                    else:
                        # This is a regular organization membership
                        session.add(OrganizationMembership(organization_id=connection_id, person_id=obj_id))
                        session.commit()
                elif connection_type == "field_of_study":
                    session.add(PersonFieldOfStudy(field_of_study_id=connection_id, person_id=obj_id))
                    session.commit()
            elif obj == Organization:
                if connection_category == "alumni":
                    session.add(PersonEducation(organization_id=obj_id, person_id=connection_id))
                    session.commit()
                else:
                    session.add(OrganizationMembership(organization_id=obj_id, person_id=connection_id))
                    session.commit()
            elif obj == Document:
                session.add(DocumentAuthorship(document_id=obj_id, person_id=connection_id))
                session.commit()
    return obj_id


@app.post("/delete", dependencies=[Depends(require_login)])
def delete(request: Request, csrf_token: Annotated[str, Form()] = ""):
    """
    Deletes an existing organization, person, or document.

    This route handles the deletion of an existing entry for an organization, person, or document
    based on the query parameters provided in the request. It expects 'type' and 'id' parameters
    in the request arguments.

    Query Parameters:
    - type (str): The type of object to delete ('org', 'person', 'doc', 'field_of_study').
    - id (int): The ID of the object to delete.

    Returns:
    - Renders the 'redirect.html' template to redirect to the search page after deletion.
    - Aborts with a 501 status code if the 'type' or 'id' parameter is missing or invalid.
    - Aborts with a 404 status code if the object to delete is not found.
    """
    verify_csrf_token(request, csrf_token)
    if len(request.query_params) != 2 or not request.query_params.get("type") or not request.query_params.get("id"):
        abort(501)
    obj_type = request.query_params.get("type")
    obj_id = to_int(request.query_params.get("id"))
    obj_dict = {"org": Organization, "person": Person, "doc": Document, "field_of_study": FieldOfStudy}
    if obj_type not in obj_dict:
        abort(404)
    obj = obj_dict[obj_type]
    stmt = select(obj).where(obj.id == obj_id)
    with Session(engine) as session:
        data = session.execute(stmt).scalar_one_or_none()
        if data:
            if obj_type == "person":
                session.query(DocumentAuthorship).filter(DocumentAuthorship.person_id == obj_id).delete()
                session.query(OrganizationMembership).filter(OrganizationMembership.person_id == obj_id).delete()
                session.query(PersonFieldOfStudy).filter(PersonFieldOfStudy.person_id == obj_id).delete()
                session.query(PersonEducation).filter(PersonEducation.person_id == obj_id).delete()
                delete_person_entries(session, obj_id)
            elif obj_type == "org":
                session.query(OrganizationMembership).filter(OrganizationMembership.organization_id == obj_id).delete()
                session.query(PersonEducation).filter(PersonEducation.organization_id == obj_id).delete()
            elif obj_type == "doc":
                session.query(DocumentAuthorship).filter(DocumentAuthorship.document_id == obj_id).delete()
            elif obj_type == "field_of_study":
                session.query(PersonFieldOfStudy).filter(PersonFieldOfStudy.field_of_study_id == obj_id).delete()
            old_files = [getattr(data, key) for key in FILE_FIELDS if getattr(data, key, None)]
            session.delete(data)
            session.commit()
        else:
            abort(404)

    for old_file in old_files:
        (BASE_DIR / old_file).unlink(missing_ok=True)

    return render(request, "redirect.html", url="/search")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="localhost", port=5000, reload=True)
