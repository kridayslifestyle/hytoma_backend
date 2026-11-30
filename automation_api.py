import os
from datetime import timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, StrictBool
from psycopg.types.json import Jsonb

from auth import require_admin
from db import db_connect
from campaigns.api import eligible_templates
from campaigns.content import requirements

router = APIRouter(
    prefix="/admin/automations",
    tags=["Marketing Automation"],
    dependencies=[Depends(require_admin)],
)


# =========================================================
# DATABASE INITIALIZATION
# =========================================================


def initialize_automations():
    with db_connect() as conn, conn.cursor() as cur:
        cur.execute("""
            CREATE TABLE IF NOT EXISTS marketing_automations (
                id BIGSERIAL PRIMARY KEY,

                name TEXT NOT NULL,

                source_id BIGINT NOT NULL UNIQUE
                    REFERENCES marketing_campaigns(id),

                template_snapshot JSONB NOT NULL,

                condition TEXT NOT NULL
                    CHECK(condition IN ('delivered', 'read')),

                mode TEXT NOT NULL,

                due_at TIMESTAMPTZ NOT NULL,

                state TEXT NOT NULL DEFAULT 'waiting'
                    CHECK(state IN (
                        'waiting',
                        'queued',
                        'empty',
                        'cancelled',
                        'review'
                    )),

                child_id BIGINT UNIQUE
                    REFERENCES marketing_campaigns(id),

                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
        """)


# =========================================================
# AUTOMATION CONFIGURATION
# =========================================================


def automation_enabled():
    return os.getenv("MARKETING_AUTOMATION_ENABLED", "").lower() == "true"


def is_internal_test_campaign(cur, campaign_id):

    from campaigns.bulk import (
        allowed_numbers,
        mode_limit,
    )

    test_numbers = allowed_numbers()

    if not test_numbers:
        return False

    cur.execute(
        """
        SELECT c.phone

        FROM campaign_recipients r

        JOIN contacts c
            ON c.id = r.contact_id

        WHERE r.campaign_id = %s

    """,
        (campaign_id,),
    )

    recipients = cur.fetchall()

    if not recipients:
        return False

    if len(recipients) > mode_limit("pilot"):
        return False

    return all(row["phone"] in test_numbers for row in recipients)


class AutomationCreate(BaseModel):

    name: str = Field(min_length=1, max_length=100)

    source_id: int

    template_id: str

    condition: Literal["delivered", "read"] = "delivered"

    delay_minutes: int | None = Field(default=None, ge=10, le=10080)

    delay_hours: int | None = Field(default=None, ge=24, le=168)

    confirmed: StrictBool


# =========================================================
# LIST AUTOMATIONS
# =========================================================


@router.get("")
def list_automations():

    with db_connect() as conn, conn.cursor() as cur:

        cur.execute("""
            SELECT
                a.id,
                a.name,
                a.source_id,
                a.condition,
                a.mode,
                a.due_at,
                a.state,
                a.child_id,

                c.name AS source_name,

                b.status AS child_status,

                a.template_snapshot->>'name'
                    AS template_name

            FROM marketing_automations a

            JOIN marketing_campaigns c
                ON c.id = a.source_id

            LEFT JOIN marketing_campaigns b
                ON b.id = a.child_id

            ORDER BY a.id DESC
        """)

        rules = cur.fetchall()

        cur.execute("""
            SELECT id, name, send_mode

            FROM marketing_campaigns c

            WHERE status = 'completed'

                AND finished_at IS NOT NULL

                AND NOT EXISTS (
                    SELECT 1
                    FROM marketing_automations a
                    WHERE a.source_id = c.id
                       OR a.child_id = c.id
                )

            ORDER BY id DESC

            LIMIT 200
        """)

        sources = cur.fetchall()

        for source in sources:

            source["internal_test"] = is_internal_test_campaign(
                cur,
                source["id"],
            )

        return {
            "rules": rules,
            "sources": sources,
            "enabled": automation_enabled(),
        }


# =========================================================
# CREATE AUTOMATION
# =========================================================


@router.post("", status_code=201)
def create_automation(p: AutomationCreate):

    from campaigns.bulk import mode_enabled

    # =====================================================
    # BASIC VALIDATION
    # =====================================================

    if not p.confirmed or not p.name.strip():
        raise HTTPException(
            422,
            "Confirm the follow-up and enter a name."
        )

    if not automation_enabled():
        raise HTTPException(
            403,
            "Automation sending is disabled."
        )

    # =====================================================
    # TEMPLATE VALIDATION
    # =====================================================

    template = next(
        (
            t for t in eligible_templates()
            if str(t.get("id")) == p.template_id
        ),
        None,
    )

    if not template:
        raise HTTPException(
            422,
            "Choose an approved marketing template."
        )

    req = requirements(template)

    if req["media_required"] or req["fields"]:
        raise HTTPException(
            422,
            "This version supports templates "
            "without media or variables."
        )

    # =====================================================
    # DATABASE CONNECTION
    # =====================================================

    with db_connect() as conn, conn.cursor() as cur:

        cur.execute(
            """
            SELECT *
            FROM marketing_campaigns
            WHERE id = %s
            FOR UPDATE
            """,
            (p.source_id,),
        )

        source = cur.fetchone()

        if (
            not source
            or source["status"] != "completed"
            or not source["finished_at"]
        ):
            raise HTTPException(
                409,
                "Select a completed campaign."
            )

        # =================================================
        # RESOLVE SELECTED DELAY
        # =================================================

        if p.delay_minutes is not None:
            delay_minutes = p.delay_minutes

        elif p.delay_hours is not None:
            delay_minutes = p.delay_hours * 60

        else:
            raise HTTPException(
                422,
                "Select an automation delay."
            )

        # =================================================
        # INTERNAL TEST ELIGIBILITY
        # =================================================

        internal_test = is_internal_test_campaign(
            cur,
            p.source_id,
        )

        short_delays = {
            10,
            30,
            60,
        }

        normal_delays = {
            1440,
            2880,
            4320,
            5760,
            7200,
            8640,
            10080,
        }

        # Use source campaign mode by default.

        automation_mode = source["send_mode"]

        # =================================================
        # SHORT DELAY VALIDATION
        # =================================================

        if delay_minutes in short_delays:

            if not internal_test:
                raise HTTPException(
                    403,
                    "Short delays are available only "
                    "for authorized internal test contacts."
                )

            # Authorized internal follow-ups must run
            # in pilot mode.

            automation_mode = "pilot"

        elif delay_minutes not in normal_delays:

            raise HTTPException(
                422,
                "Invalid automation delay."
            )

        # =================================================
        # SENDING MODE VALIDATION
        # =================================================

        if automation_mode not in ("pilot", "production"):
            raise HTTPException(
                422,
                "Unsupported campaign mode."
            )

        if not mode_enabled(automation_mode):

            raise HTTPException(
                403,
                f"{automation_mode.capitalize()} "
                "sending mode is disabled. "
                "Check Railway variables."
            )

        # =================================================
        # PREVENT UNSUPPORTED CHAINED FOLLOW-UPS
        # =================================================

        cur.execute(
            """
            SELECT 1
            FROM marketing_automations
            WHERE child_id = %s
            """,
            (p.source_id,),
        )

        if cur.fetchone():
            raise HTTPException(
                409,
                "Follow-up campaigns cannot be "
                "used as sources yet."
            )

        # =================================================
        # CREATE AUTOMATION
        # =================================================

        cur.execute(
            """
            INSERT INTO marketing_automations (
                name,
                source_id,
                template_snapshot,
                condition,
                mode,
                due_at
            )

            VALUES (
                %s,
                %s,
                %s,
                %s,
                %s,
                NOW() + %s
            )

            ON CONFLICT(source_id) DO NOTHING

            RETURNING id
            """,
            (
                p.name.strip(),
                p.source_id,
                Jsonb(template),
                p.condition,
                automation_mode,
                timedelta(minutes=delay_minutes),
            ),
        )

        row = cur.fetchone()

        if not row:
            raise HTTPException(
                409,
                "An automation already exists "
                "for this campaign."
            )

        return row


# =========================================================
# CANCEL WAITING AUTOMATION
# =========================================================


@router.post("/{rule_id}/cancel")
def cancel_automation(rule_id: int):

    with db_connect() as conn, conn.cursor() as cur:

        cur.execute(
            """
            UPDATE marketing_automations

            SET state = 'cancelled'

            WHERE id = %s
              AND state = 'waiting'

            RETURNING id

        """,
            (rule_id,),
        )

        if not cur.fetchone():
            raise HTTPException(
                409,
                "Only waiting rules can be cancelled. "
                "Manage queued sends in Campaign Manager.",
            )

    return {"state": "cancelled"}


# =========================================================
# RECIPIENT ELIGIBILITY
# =========================================================

ELIGIBILITY = """
    r.send_status = 'accepted'

    AND s.delivery_status IN ('delivered', 'read')

    AND (
        %s <> 'read'
        OR s.delivery_status = 'read'
    )

    AND NOT EXISTS (
        SELECT 1
        FROM inbound_events e

        WHERE e.phone = c.phone
          AND e.created_at >= r.attempted_at
    )

    AND NOT EXISTS (
        SELECT 1
        FROM marketing_manual_messages m

        WHERE m.contact_id = c.id
          AND m.created_at >= r.attempted_at
    )

    AND NOT EXISTS (
        SELECT 1
        FROM campaign_recipients later

        WHERE later.contact_id = c.id
          AND later.attempted_at > r.attempted_at
    )

    AND c.archived_at IS NULL

    AND c.consent_status = 'opted_in'

    AND NOT EXISTS (
        SELECT 1
        FROM leads l

        WHERE l.phone = c.phone
          AND l.status = 'opted_out'
    )

    AND c.phone !~ '^120255501[0-9]{2}$'
"""


# =========================================================
# PROCESS DUE AUTOMATION
# =========================================================


def queue_due_automation(mode):

    from campaigns.bulk import eligible_contact, mode_limit

    if not automation_enabled():
        return

    with db_connect() as conn, conn.cursor() as cur:

        cur.execute(
            """
            SELECT *
            FROM marketing_automations

            WHERE state = 'waiting'

              AND mode = %s

              AND due_at <= NOW()

            ORDER BY due_at, id

            LIMIT 1

            FOR UPDATE SKIP LOCKED

        """,
            (mode,),
        )

        a = cur.fetchone()

        if not a:
            return

        cur.execute("SELECT NOW() AS now")

        now = cur.fetchone()["now"]

        # Do not automatically send very old scheduled jobs
        # after extended server downtime.

        if now - a["due_at"] > timedelta(hours=24):

            cur.execute(
                """
                UPDATE marketing_automations
                SET state = 'review'
                WHERE id = %s
            """,
                (a["id"],),
            )

            return

        # Identify eligible campaign recipients.

        cur.execute(
            """
            SELECT
                c.id,
                c.phone,
                c.consent_status,
                c.archived_at,
                FALSE AS blocked

            FROM campaign_recipients r

            JOIN contacts c
                ON c.id = r.contact_id

            JOIN whatsapp_message_statuses s
                ON s.whatsapp_message_id = r.wamid

            WHERE r.campaign_id = %s

            AND """
            + ELIGIBILITY
            + """

            ORDER BY c.id

        """,
            (
                a["source_id"],
                a["condition"],
            ),
        )

        rows = [r for r in cur.fetchall() if eligible_contact(r, mode)]

        if len(rows) > mode_limit(mode):
            state = "review"

        elif not rows:
            state = "empty"

        else:
            state = "queued"

        if state != "queued":

            cur.execute(
                """
                UPDATE marketing_automations

                SET state = %s

                WHERE id = %s
            """,
                (
                    state,
                    a["id"],
                ),
            )

            return

        # Create the follow-up campaign.

        t = a["template_snapshot"]

        cur.execute(
            """
            INSERT INTO marketing_campaigns (
                name,
                template_id,
                template_name,
                template_language,
                template_snapshot,
                audience_filters,
                status,
                started_at,
                send_mode
            )

            VALUES (
                %s,
                %s,
                %s,
                %s,
                %s,
                %s,
                'running',
                NOW(),
                %s
            )

            RETURNING id

        """,
            (
                f"Follow-up #{a['id']}: {a['name']}",
                str(t["id"]),
                t["name"],
                t["language"],
                Jsonb(t),
                Jsonb(
                    {
                        "contact_types": [],
                        "location": "",
                        "tag": "",
                    }
                ),
                mode,
            ),
        )

        child = cur.fetchone()["id"]

        # Add the saved follow-up recipients.

        cur.executemany(
            """
            INSERT INTO campaign_recipients (
                campaign_id,
                contact_id
            )

            VALUES (%s, %s)

        """,
            [(child, r["id"]) for r in rows],
        )

        # Mark automation as queued.

        cur.execute(
            """
            UPDATE marketing_automations

            SET
                state = 'queued',
                child_id = %s

            WHERE id = %s

        """,
            (
                child,
                a["id"],
            ),
        )


# =========================================================
# FINAL RECIPIENT CHECK BEFORE ACTUAL SENDING
# =========================================================


def check_automation_recipient(
    cur,
    campaign_id,
    contact_id,
):

    cur.execute(
        """
        SELECT *
        FROM marketing_automations

        WHERE child_id = %s

    """,
        (campaign_id,),
    )

    a = cur.fetchone()

    # Existing normal campaigns are unaffected.

    if not a:
        return "ok"

    if not automation_enabled():
        return "pause"

    cur.execute(
        """
        SELECT 1

        FROM campaign_recipients r

        JOIN contacts c
            ON c.id = r.contact_id

        JOIN whatsapp_message_statuses s
            ON s.whatsapp_message_id = r.wamid

        WHERE r.campaign_id = %s

          AND r.contact_id = %s

          AND """ + ELIGIBILITY,
        (
            a["source_id"],
            contact_id,
            a["condition"],
        ),
    )

    return "ok" if cur.fetchone() else "skip"
