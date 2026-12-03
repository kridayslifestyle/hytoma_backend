
"""HYTOMA V2 Lead Edit API tests.

Uses a fake database connection.
No PostgreSQL or Meta API calls are made.
"""

from contextlib import contextmanager
from unittest.mock import patch

from fastapi import HTTPException

import sales_management_api as api


class FakeCursor:
    def __init__(self):
        self.query = None
        self.params = None
        self.result = {"phone": "919999999999"}

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    def execute(self, query, params=None):
        self.query = query
        self.params = params

    def fetchone(self):
        return self.result


class FakeConnection:
    def __init__(self, cursor):
        self.fake_cursor = cursor

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    def cursor(self, **kwargs):
        return self.fake_cursor


@contextmanager
def fake_db_connect(cursor):
    yield FakeConnection(cursor)


def call_api(payload, cursor):
    # Patching the module's database connector
    # prevents any real PostgreSQL connection.
    with patch.object(
        api,
        "db_connect",
        side_effect=lambda: fake_db_connect(cursor),
    ):
        return api.edit_lead_details(
            phone="919999999999",
            payload=payload,
        )


def test_new_fields():
    cursor = FakeCursor()

    payload = api.LeadDetailsUpdate(
        project_type="3BHK",
        automation_type="Full Home Automation",
    )

    result = call_api(payload, cursor)

    sql = cursor.query.lower()

    assert "project_type = %s" in sql
    assert "automation_type = %s" in sql

    assert cursor.params == (
        "3BHK",
        "Full Home Automation",
        "919999999999",
    )

    assert result["status"] == "updated"

    print("PASS: Project Type and Automation Type")


def test_existing_fields():
    cursor = FakeCursor()

    payload = api.LeadDetailsUpdate(
        project_status="completed",
        completion_timeline="Within 1 Month",
        project_location="KPHB, Hyderabad",
        preferred_site_visit="Friday",
    )

    call_api(payload, cursor)

    sql = cursor.query.lower()

    assert "project_status = %s" in sql
    assert "completion_timeline = %s" in sql
    assert "project_location = %s" in sql
    assert "preferred_site_visit = %s" in sql

    assert cursor.params[-1] == "919999999999"

    print("PASS: Existing lead fields preserved")


def test_empty_values():
    cursor = FakeCursor()

    payload = api.LeadDetailsUpdate(
        project_type="",
        automation_type="",
    )

    call_api(payload, cursor)

    assert cursor.params == (
        None,
        None,
        "919999999999",
    )

    print("PASS: Empty values converted to NULL")


def test_no_fields():
    cursor = FakeCursor()

    try:
        call_api(
            api.LeadDetailsUpdate(),
            cursor,
        )
    except HTTPException as exc:
        assert exc.status_code == 422
    else:
        raise AssertionError(
            "Empty update was incorrectly accepted"
        )

    assert cursor.query is None

    print("PASS: Empty update rejected")


def test_parameterized_sql():
    cursor = FakeCursor()

    unsafe_text = "Villa'; DROP TABLE leads; --"

    payload = api.LeadDetailsUpdate(
        project_type=unsafe_text,
    )

    call_api(payload, cursor)

    assert unsafe_text not in cursor.query
    assert cursor.params[0] == unsafe_text

    print("PASS: Customer input remains parameterized")


if __name__ == "__main__":
    print("\nHYTOMA V2 LEAD EDIT API TEST\n")

    test_new_fields()
    test_existing_fields()
    test_empty_values()
    test_no_fields()
    test_parameterized_sql()

    print("\nSUCCESS: All Lead Edit API tests passed")
