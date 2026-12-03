
"""HYTOMA V2 isolated PostgreSQL integration test.

Uses ONLY the local Docker PostgreSQL database.
Never connects to Railway or sends WhatsApp messages.
"""

import os
from unittest.mock import patch
from urllib.parse import urlparse

import psycopg
from psycopg.rows import dict_row

import db
import sales_management_api as sales_api
from qualification import decide_next
from test_safety import require_test_database


def verified_test_url():
    url = require_test_database()
    parsed = urlparse(url)

    # Explicitly restrict this test to our local Docker DB.
    if parsed.hostname not in {"127.0.0.1", "localhost"}:
        raise RuntimeError("Only localhost PostgreSQL is allowed")

    if parsed.port != 55432:
        raise RuntimeError("Unexpected test database port")

    if parsed.path != "/hytoma_test":
        raise RuntimeError("Unexpected test database name")

    if parsed.username != "hytoma_test":
        raise RuntimeError("Unexpected test database user")

    if os.getenv("DATABASE_URL") == url:
        raise RuntimeError("Test URL matches production URL")

    return url


def test_connection(url):
    with psycopg.connect(url, connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT current_database(), current_user"
            )
            database, username = cur.fetchone()

    assert database == "hytoma_test"
    assert username == "hytoma_test"

    print("PASS: Connected to isolated Docker database")


def test_schema(url):
    def local_connection():
        return psycopg.connect(
            url,
            row_factory=dict_row,
            connect_timeout=5,
        )

    # Redirect db.py's connection function only
    # while executing initialization.
    with patch.object(
        db,
        "db_connect",
        side_effect=local_connection,
    ):
        db.initialize_database()

    required_columns = {
        "project_type",
        "automation_type",
        "flow_version",
        "project_status",
        "completion_timeline",
        "project_location",
        "preferred_site_visit",
    }

    with local_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT column_name
                FROM information_schema.columns
                WHERE table_schema = 'public'
                  AND table_name = 'leads'
                """
            )

            found = {
                row["column_name"]
                for row in cur.fetchall()
            }

    missing = required_columns - found

    assert not missing, f"Missing columns: {missing}"

    print("PASS: HYTOMA schema initialized")
    print("PASS: Version 2 columns exist")

    return local_connection


def test_version_compatibility(connect):
    old_phone = "919999999901"
    new_phone = "919999999902"

    # Generate actual V2 qualification data.
    lead, _ = decide_next(None, "Hi")
    lead, _ = decide_next(lead, "project_3bhk")
    lead, _ = decide_next(lead, "automation_full")
    lead, _ = decide_next(lead, "status_completed")
    lead, _ = decide_next(lead, "KPHB, Hyderabad")
    lead, _ = decide_next(lead, "Friday")

    assert lead["status"] == "completed"

    with connect() as conn:
        with conn.cursor() as cur:
            # Isolate cleanup to the two test numbers.
            cur.execute(
                """
                DELETE FROM leads
                WHERE phone IN (%s, %s)
                """,
                (old_phone, new_phone),
            )

            # Legacy lead: omit flow_version.
            # Database must assign its default of 1.
            cur.execute(
                """
                INSERT INTO leads (
                    phone,
                    step,
                    status,
                    project_status
                )
                VALUES (%s, %s, %s, %s)
                """,
                (
                    old_phone,
                    "closed",
                    "completed",
                    "completed",
                ),
            )

            # Version 2 lead with qualification fields.
            cur.execute(
                """
                INSERT INTO leads (
                    phone,
                    step,
                    status,
                    flow_version,
                    project_type,
                    automation_type,
                    project_status,
                    completion_timeline,
                    project_location,
                    preferred_site_visit
                )
                VALUES (
                    %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s
                )
                """,
                (
                    new_phone,
                    lead["step"],
                    lead["status"],
                    lead["flow_version"],
                    lead["project_type"],
                    lead["automation_type"],
                    lead["project_status"],
                    lead["completion_timeline"],
                    lead["project_location"],
                    lead["preferred_site_visit"],
                ),
            )

            cur.execute(
                """
                SELECT *
                FROM leads
                WHERE phone IN (%s, %s)
                """,
                (old_phone, new_phone),
            )

            records = {
                row["phone"]: row
                for row in cur.fetchall()
            }

    old = records[old_phone]
    new = records[new_phone]

    assert old["flow_version"] == 1
    assert old["project_type"] is None
    assert old["automation_type"] is None

    assert new["flow_version"] == 2
    assert new["project_type"] == "3BHK"
    assert new["automation_type"] == "Full Home Automation"
    assert new["project_status"] == "completed"
    assert new["project_location"] == "KPHB, Hyderabad"
    assert new["preferred_site_visit"] == "Friday"

    print("PASS: Legacy leads default to Version 1")
    print("PASS: Version 2 qualification data persists")

    return new_phone


def test_edit_api(connect, phone):
    payload = sales_api.LeadDetailsUpdate(
        project_type="Villa",
        automation_type="Semi Automation",
        project_location="Vijayawada",
        preferred_site_visit="Next Monday",
    )

    # Replace only the lead-edit API's DB connection.
    with patch.object(
        sales_api,
        "db_connect",
        side_effect=connect,
    ):
        response = sales_api.edit_lead_details(
            phone=phone,
            payload=payload,
        )

    assert response["status"] == "updated"

    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    project_type,
                    automation_type,
                    project_location,
                    preferred_site_visit
                FROM leads
                WHERE phone = %s
                """,
                (phone,),
            )

            saved = cur.fetchone()

    assert saved["project_type"] == "Villa"
    assert saved["automation_type"] == "Semi Automation"
    assert saved["project_location"] == "Vijayawada"
    assert saved["preferred_site_visit"] == "Next Monday"

    print("PASS: Lead Edit API persists changes in PostgreSQL")


if __name__ == "__main__":
    print("\nHYTOMA V2 POSTGRESQL INTEGRATION TEST\n")

    test_url = verified_test_url()

    test_connection(test_url)
    connection_factory = test_schema(test_url)

    phone = test_version_compatibility(
        connection_factory
    )

    test_edit_api(connection_factory, phone)

    print(
        "\nSUCCESS: PostgreSQL integration tests passed"
    )
