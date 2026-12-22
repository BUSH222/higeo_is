"""The titles of the academies of the Soviet republics became "другое" (issue #87)."""

import pytest

from helper import ACADEMIC_DEGREE_OTHER, ACADEMIC_DEGREE_TO_LIST, MULTIPLE_CHOICE_FIELDS


@pytest.mark.parametrize(
    "list_type",
    ["acad_full_members_azssr", "acad_corresponding_members_uassr", "acad_corresponding_members_azssr"],
)
def test_republic_lists_are_gone(client, list_type):
    assert client.get(f"/list_custom?type={list_type}").status_code == 404


def test_other_is_a_choice_without_a_list():
    assert MULTIPLE_CHOICE_FIELDS["academic_degree"][-1] == ACADEMIC_DEGREE_OTHER
    assert ACADEMIC_DEGREE_OTHER not in ACADEMIC_DEGREE_TO_LIST
