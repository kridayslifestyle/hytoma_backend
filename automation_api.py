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
from campaigns.content import requirements
from automation_media import (
    initialize_automation_media,
    upload_automation_media,
    claim_step_media,
    prepare_step_media,
    attach_step_media,
)

from campaigns.content import requirements

from automation_controls import (
    initialize_workflow_controls,
    workflow_action,
)

router = APIRouter(
    prefix="/admin/automations",
    tags=["Marketing Automation"],
    dependencies=[Depends(require_admin)],
)

router.post(
    "/media",
    status_code=201,
)(upload_automation_media)


router.post("/{rule_id}/control")(workflow_action)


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

        cur.execute("""
            ALTER TABLE marketing_automations

                ADD COLUMN IF NOT EXISTS root_source_id BIGINT
                    REFERENCES marketing_campaigns(id),

                ADD COLUMN IF NOT EXISTS step_no INTEGER
                    NOT NULL DEFAULT 1,

                ADD COLUMN IF NOT EXISTS total_steps INTEGER
                    NOT NULL DEFAULT 1,

                ADD COLUMN IF NOT EXISTS remaining_steps JSONB
                    NOT NULL DEFAULT '[]'::jsonb,

                ADD COLUMN IF NOT EXISTS template_values JSONB
                    NOT NULL DEFAULT '{}'::jsonb;
        """)

        initialize_automation_media(cur)

        initialize_workflow_controls(cur)


# =========================================================
# AUTOMATION ENABLED
# =========================================================


def automation_enabled():

    return (
        os.getenv(
            "MARKETING_AUTOMATION_ENABLED",
            "",
        ).lower()
        == "true"
    )


# =========================================================
# INTERNAL TEST VALIDATION
# =========================================================


def is_internal_test_campaign(cur, campaign_id):

    from campaigns.bulk import (
        allowed_numbers,
        mode_limit,
    )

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

    rows = cur.fetchall()

    allowed = allowed_numbers()

    return bool(
        rows
        and allowed
        and len(rows) <= mode_limit("pilot")
        and all(r["phone"] in allowed for r in rows)
    )


# =========================================================
# REQUEST MODELS
# =========================================================


class FollowupStep(BaseModel):

    template_id: str

    condition: Literal["delivered", "read"] = "delivered"

    delay_minutes: int = Field(
        ge=10,
        le=10080,
    )

    values: dict[str, str] = Field(
        default_factory=dict,
        max_length=50,
    )

    media_asset_id: str | None = Field(
        default=None,
        max_length=36,
    )


class AutomationCreate(BaseModel):

    name: str = Field(
        min_length=1,
        max_length=100,
    )

    source_id: int

    # Backward compatibility.

    template_id: str | None = None

    condition: Literal["delivered", "read"] = "delivered"

    delay_minutes: int | None = Field(
        default=None,
        ge=10,
        le=10080,
    )

    delay_hours: int | None = Field(
        default=None,
        ge=24,
        le=168,
    )

    # Multi-step workflow.

    steps: list[FollowupStep] | None = Field(
        default=None,
        min_length=1,
        max_length=3,
    )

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
                a.step_no,
                a.total_steps,
                a.paused_at,

                c.name AS source_name,

                b.status AS child_status,

                a.template_snapshot->>'name'
                    AS template_name,

                jsonb_array_length(a.remaining_steps)
                    AS remaining_count,

                COALESCE(
                    a.root_source_id,
                    a.source_id
                ) AS workflow_id,

                NOT EXISTS (

                    SELECT 1

                    FROM marketing_automations n

                    WHERE COALESCE(
                        n.root_source_id,
                        n.source_id
                    ) = COALESCE(
                        a.root_source_id,
                        a.source_id
                    )

                    AND n.step_no > a.step_no

                ) AS latest_step

            FROM marketing_automations a

            JOIN marketing_campaigns c
                ON c.id = a.source_id

            LEFT JOIN marketing_campaigns b
                ON b.id = a.child_id

            ORDER BY a.id DESC
        """)

        rules = cur.fetchall()

        cur.execute("""
            SELECT
                id,
                name,
                send_mode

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
# CREATE MULTI-STEP AUTOMATION
# =========================================================


@router.post("", status_code=201)
def create_automation(p: AutomationCreate):

    from campaigns.bulk import mode_enabled

    if not p.confirmed or not p.name.strip():

        raise HTTPException(422, "Confirm the follow-up and enter a name.")

    if not automation_enabled():

        raise HTTPException(403, "Automation sending is disabled.")

    # Resolve new or legacy workflow configuration.

    if p.steps is not None:

        steps = p.steps

    else:

        delay = (
            p.delay_minutes
            if p.delay_minutes is not None
            else (p.delay_hours or 0) * 60
        )

        allowed = {
            10,
            30,
            60,
            1440,
            2880,
            4320,
            5760,
            7200,
            8640,
            10080,
        }

        if not p.template_id or delay not in allowed:

            raise HTTPException(422, "Select a valid template and delay.")

        steps = [
            FollowupStep(
                template_id=p.template_id,
                condition=p.condition,
                delay_minutes=delay,
            )
        ]

    # Validate every approved template.

    templates = {str(t.get("id")): t for t in eligible_templates()}

    saved = []

    for step in steps:

        t = templates.get(step.template_id)

        if not t:
            raise HTTPException(
                422,
                "Choose approved marketing templates.",
            )

        req = requirements(t)

        values = {key: value.strip() for key, value in step.values.items()}

        if set(values) != set(req["fields"]) or any(
            not v or len(v) > 500 or any(ord(c) < 32 for c in v)
            for v in values.values()
        ):
            raise HTTPException(
                422,
                "Enter all required template variables " "(1–500 characters).",
            )

        saved.append(
            {
                "template": t,
                "condition": step.condition,
                "delay": step.delay_minutes,
                "values": values,
                "media_asset_id": step.media_asset_id,
            }
        )

    saved_steps = []

    for step in steps:

        template = templates.get(step.template_id)

        if not template:

            raise HTTPException(422, "Choose approved marketing templates.")

        req = requirements(template)

        if req["media_required"] or req["fields"]:

            raise HTTPException(
                422, "Only templates without media " "or variables are supported."
            )

        saved_steps.append(
            {
                "template": template,
                "condition": step.condition,
                "delay": step.delay_minutes,
            }
        )

    # Validate all delays.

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

    if any(step["delay"] not in (short_delays | normal_delays) for step in saved_steps):

        raise HTTPException(422, "Invalid automation delay.")

    with db_connect() as conn, conn.cursor() as cur:

        # Verify source campaign.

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

        if not source or source["status"] != "completed" or not source["finished_at"]:

            raise HTTPException(409, "Select a completed campaign.")

        mode = source["send_mode"]

        # Short delays require internal test eligibility.

        if any(step["delay"] in short_delays for step in saved_steps):

            if not is_internal_test_campaign(
                cur,
                p.source_id,
            ):

                raise HTTPException(
                    403, "Short delays require authorized " "internal test contacts."
                )

            # Entire sequence runs in pilot mode.

            mode = "pilot"

        if mode not in ("pilot", "production") or not mode_enabled(mode):

            raise HTTPException(403, "Selected sending mode is disabled.")

        # Prevent external duplicate chains.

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
                409, "Select an original campaign, " "not a generated follow-up."
            )

        # Save first step and remaining sequence.

        first = saved[0]

        cur.execute(
            """
            INSERT INTO marketing_automations (
                name,
                source_id,
                template_snapshot,
                condition,
                mode,
                due_at,
                root_source_id,
                step_no,
                total_steps,
                remaining_steps,
                template_values
            )
            VALUES (
                %s, %s, %s, %s, %s,
                NOW() + %s,
                %s, 1, %s, %s, %s
            )

            ON CONFLICT(source_id) DO NOTHING

            RETURNING id
            """,
            (
                p.name.strip(),
                p.source_id,
                Jsonb(first["template"]),
                first["condition"],
                mode,
                timedelta(minutes=first["delay"]),
                p.source_id,
                len(saved),
                Jsonb(saved[1:]),
                Jsonb(first["values"]),
            ),
        )

        row = cur.fetchone()

        if not row:
            raise HTTPException(
                409,
                "An automation already exists " "for this campaign.",
            )

        claim_step_media(
            cur,
            p.source_id,
            saved,
        )

        return row


# =========================================================
# CANCEL WAITING STEP
# =========================================================


@router.post("/{rule_id}/cancel")
def cancel_automation(rule_id: int):

    from automation_controls import WorkflowAction

    return workflow_action(
        rule_id,
        WorkflowAction(
            action="cancel",
            confirmed=True,
        ),
    )


# =========================================================
# RECIPIENT ELIGIBILITY
# =========================================================

ELIGIBILITY = """

    r.send_status = 'accepted'

    AND s.delivery_status IN (
        'delivered',
        'read'
    )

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
# ORIGINAL CAMPAIGN REPLY CHECK
# =========================================================

ROOT_CHECK = """

    AND EXISTS (

        SELECT 1

        FROM campaign_recipients original

        WHERE original.campaign_id = %s

          AND original.contact_id = c.id

          AND NOT EXISTS (

              SELECT 1

              FROM inbound_events e

              WHERE e.phone = c.phone

                AND e.created_at >= original.attempted_at
          )

          AND NOT EXISTS (

              SELECT 1

              FROM marketing_manual_messages m

              WHERE m.contact_id = c.id

                AND m.created_at >= original.attempted_at
          )
    )
"""


# =========================================================
# ADVANCE TO NEXT FOLLOW-UP STEP
# =========================================================


def advance_sequence(cur, mode):

    cur.execute(
        """
        SELECT a.*, c.finished_at

        FROM marketing_automations a

        JOIN marketing_campaigns c
            ON c.id = a.child_id

        WHERE a.state = 'queued'

        AND a.paused_at IS NULL

        AND a.mode = %s

        AND c.status = 'completed'
        AND c.finished_at IS NOT NULL

        AND jsonb_array_length(a.remaining_steps) > 0

        AND NOT EXISTS (
            SELECT 1
            FROM marketing_automations n
            WHERE n.source_id = a.child_id
        )

        ORDER BY a.id

        LIMIT 1

        FOR UPDATE OF a SKIP LOCKED
        """,
        (mode,),
    )

    a = cur.fetchone()

    if not a:
        return

    step, *rest = a["remaining_steps"]

    cur.execute(
        """
        INSERT INTO marketing_automations (
            name,
            source_id,
            template_snapshot,
            condition,
            mode,
            due_at,
            root_source_id,
            step_no,
            total_steps,
            remaining_steps,
            template_values
        )

        VALUES (
            %s, %s, %s, %s, %s, %s,
            %s, %s, %s, %s, %s
        )

        ON CONFLICT(source_id) DO NOTHING
        """,
        (
            a["name"],
            a["child_id"],
            Jsonb(step["template"]),
            step["condition"],
            mode,
            max(
                a["finished_at"],
                a["resumed_at"] or a["finished_at"],
            )
            + timedelta(minutes=step["delay"]),
            a["root_source_id"] or a["source_id"],
            a["step_no"] + 1,
            a["total_steps"],
            Jsonb(rest),
            Jsonb(step.get("values", {})),
        ),
    )


# =========================================================
# PROCESS DUE AUTOMATION
# =========================================================


def queue_due_automation(mode):

    from campaigns.bulk import (
        eligible_contact,
        mode_limit,
    )

    if not automation_enabled():
        return

    with db_connect() as conn, conn.cursor() as cur:

        # Schedule the next step of completed campaigns.

        advance_sequence(cur, mode)

        # Find the next due automation.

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

        # Prevent stale automatic sends after downtime.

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

        # Select currently eligible recipients.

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

            AND """ + ELIGIBILITY + ROOT_CHECK + " ORDER BY c.id",
            (
                a["source_id"],
                a["condition"],
                a["root_source_id"] or a["source_id"],
            ),
        )

        rows = [r for r in cur.fetchall() if eligible_contact(r, mode)]

        # Check recipient limits.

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

        # Generate a campaign for this follow-up step.

        t = a["template_snapshot"]

        try:

            media = prepare_step_media(cur, a)

        except HTTPException:

            cur.execute(
                """
                UPDATE marketing_automations
                SET state = 'review'
                WHERE id = %s
                """,
                (a["id"],),
            )

            return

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
                send_mode,
                template_values
            )

            VALUES (
                %s, %s, %s, %s, %s, %s,
                'running', NOW(), %s, %s
            )

            RETURNING id
            """,
            (
                (f"Follow-up " f"{a['step_no']}/{a['total_steps']}: " f"{a['name']}"),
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
                Jsonb(a["template_values"]),
            ),
        )

        child = cur.fetchone()["id"]

        attach_step_media(
            cur,
            child,
            media,
        )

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

        cur.execute(
            """
            UPDATE marketing_automations

            SET state = 'queued',
                child_id = %s

            WHERE id = %s
            """,
            (
                child,
                a["id"],
            ),
        )


# =========================================================
# FINAL ELIGIBILITY CHECK BEFORE SEND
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

    # Normal campaigns remain unaffected.

    if not a:
        return "ok"

    if (not automation_enabled()
    or a["paused_at"]
    or a["state"] != "queued"
    ):
        return "pause"

    # Recheck replies and eligibility just before sending.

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

          AND """ + ELIGIBILITY + ROOT_CHECK,
        (
            a["source_id"],
            contact_id,
            a["condition"],
            a["root_source_id"] or a["source_id"],
        ),
    )

    return "ok" if cur.fetchone() else "skip"


@router.get("/preview")
def preview_automation(
    source_id: int,
    condition: Literal["delivered", "read"] = "delivered",
    short_delay: bool = False,
):
    from campaigns.bulk import (
        eligible_contact,
        mode_limit,
        mode_enabled,
    )

    with db_connect() as conn, conn.cursor() as cur:

        cur.execute(
            "SELECT * FROM marketing_campaigns WHERE id=%s",
            (source_id,),
        )

        source = cur.fetchone()

        if not source or source["status"] != "completed" or not source["finished_at"]:
            raise HTTPException(409, "Select a completed campaign.")

        mode = source["send_mode"]

        if short_delay:
            if not is_internal_test_campaign(cur, source_id):
                raise HTTPException(
                    403,
                    "Short delays require internal test contacts.",
                )

            mode = "pilot"

        cur.execute(
            """
            SELECT
                c.id,
                c.phone,
                c.consent_status,
                c.archived_at,
                FALSE AS blocked,
                r.send_status,
                s.delivery_status,
                COALESCE((
            """
            + ELIGIBILITY
            + ROOT_CHECK
            + """
                ), FALSE) AS passes

            FROM campaign_recipients r

            JOIN contacts c
                ON c.id = r.contact_id

            LEFT JOIN whatsapp_message_statuses s
                ON s.whatsapp_message_id = r.wamid

            WHERE r.campaign_id = %s
            """,
            (condition, source_id, source_id),
        )

        rows = cur.fetchall()

        counts = {
            "eligible": 0,
            "failed": 0,
            "not_delivered": 0,
            "not_read": 0,
            "other_excluded": 0,
        }

        for row in rows:

            if row["passes"] and eligible_contact(row, mode):
                key = "eligible"

            elif row["delivery_status"] == "failed" or row["send_status"] == "rejected":
                key = "failed"

            elif row["delivery_status"] not in (
                "delivered",
                "read",
            ):
                key = "not_delivered"

            elif condition == "read" and row["delivery_status"] != "read":
                key = "not_read"

            else:
                key = "other_excluded"

            counts[key] += 1

        return {
            **counts,
            "total": len(rows),
            "mode": mode,
            "mode_enabled": mode_enabled(mode),
            "limit": mode_limit(mode),
        }
