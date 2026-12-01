
from typing import Literal

from fastapi import HTTPException

from pydantic import BaseModel, StrictBool

from db import db_connect


class WorkflowAction(BaseModel):

    action: Literal["pause", "resume", "cancel"]

    confirmed: StrictBool


def initialize_workflow_controls(cur):

    cur.execute("""
        ALTER TABLE marketing_automations

        ADD COLUMN IF NOT EXISTS
            paused_at TIMESTAMPTZ,

        ADD COLUMN IF NOT EXISTS
            resumed_at TIMESTAMPTZ
    """)


def workflow_action(
    rule_id: int,
    payload: WorkflowAction,
):

    from campaigns.bulk import mode_enabled

    from automation_api import automation_enabled

    if not payload.confirmed:
        raise HTTPException(
            422,
            "Confirm the workflow action.",
        )

    with db_connect() as conn, conn.cursor() as cur:

        # Coordinate with the campaign sending worker.

        cur.execute("""
            SELECT pg_try_advisory_xact_lock(
                845167241
            ) AS locked
        """)

        if not cur.fetchone()["locked"]:
            raise HTTPException(
                409,
                "A campaign send is being processed. "
                "Try again shortly.",
            )

        # Identify the original workflow.

        cur.execute(
            """
            SELECT
                id,
                COALESCE(
                    root_source_id,
                    source_id
                ) AS root

            FROM marketing_automations

            WHERE id = %s
            """,
            (rule_id,),
        )

        chosen = cur.fetchone()

        if not chosen:
            raise HTTPException(
                404,
                "Workflow not found.",
            )

        # Find the latest step.

        cur.execute(
            """
            SELECT *

            FROM marketing_automations

            WHERE COALESCE(
                root_source_id,
                source_id
            ) = %s

            ORDER BY step_no DESC, id DESC

            LIMIT 1

            FOR UPDATE
            """,
            (chosen["root"],),
        )

        rule = cur.fetchone()

        if rule["id"] != rule_id:
            raise HTTPException(
                409,
                "Workflow has advanced. "
                "Refresh and select the latest step.",
            )

        child = None

        if rule["child_id"]:

            cur.execute(
                """
                SELECT *

                FROM marketing_campaigns

                WHERE id = %s

                FOR UPDATE
                """,
                (rule["child_id"],),
            )

            child = cur.fetchone()

        status = (
            child["status"]
            if child
            else None
        )

        continuing = (
            rule["state"] == "queued"
            and (
                status in ("running", "paused")

                or (
                    status == "completed"
                    and bool(rule["remaining_steps"])
                )
            )
        )

        active = (
            rule["state"] == "waiting"
            or continuing
        )

        if not active and not (
            payload.action == "cancel"
            and rule["state"] == "review"
        ):

            raise HTTPException(
                409,
                "Workflow is no longer active.",
            )

        # =========================================
        # PAUSE WORKFLOW
        # =========================================

        if payload.action == "pause":

            if rule["paused_at"]:
                raise HTTPException(
                    409,
                    "Workflow is already paused.",
                )

            if status == "paused":
                raise HTTPException(
                    409,
                    "Campaign was paused separately. "
                    "Review it in Campaign Manager.",
                )

            cur.execute(
                """
                UPDATE marketing_automations

                SET paused_at = NOW()

                WHERE id = %s
                """,
                (rule_id,),
            )

            if status == "running":

                cur.execute(
                    """
                    UPDATE marketing_campaigns

                    SET status = 'paused'

                    WHERE id = %s
                    """,
                    (rule["child_id"],),
                )

            return {
                "state": "paused",
            }

        # =========================================
        # RESUME WORKFLOW
        # =========================================

        if payload.action == "resume":

            if not rule["paused_at"]:
                raise HTTPException(
                    409,
                    "Only workflow-paused automations "
                    "can resume.",
                )

            if (
                not automation_enabled()
                or not mode_enabled(rule["mode"])
            ):

                raise HTTPException(
                    403,
                    "Automation sending mode is disabled.",
                )

            if status == "paused":

                cur.execute(
                    """
                    SELECT 1

                    FROM campaign_recipients

                    WHERE campaign_id = %s

                    AND send_status IN (
                        'sending',
                        'unknown',
                        'rejected'
                    )

                    LIMIT 1
                    """,
                    (rule["child_id"],),
                )

                if cur.fetchone():
                    raise HTTPException(
                        409,
                        "Uncertain or rejected sends "
                        "require review.",
                    )

                cur.execute(
                    """
                    UPDATE marketing_campaigns

                    SET status = 'running'

                    WHERE id = %s
                    """,
                    (rule["child_id"],),
                )

            cur.execute(
                """
                UPDATE marketing_automations

                SET due_at = CASE

                    WHEN state = 'waiting'

                    THEN GREATEST(
                        NOW(),
                        due_at + (NOW() - paused_at)
                    )

                    ELSE due_at

                END,

                paused_at = NULL,

                resumed_at = NOW()

                WHERE id = %s
                """,
                (rule_id,),
            )

            return {
                "state": "resumed",
            }

        # =========================================
        # CANCEL ENTIRE REMAINING WORKFLOW
        # =========================================

        if status in ("running", "paused"):

            cur.execute(
                """
                UPDATE marketing_campaigns

                SET status = 'cancelled',

                    finished_at = NOW()

                WHERE id = %s
                """,
                (rule["child_id"],),
            )

            cur.execute(
                """
                UPDATE campaign_recipients

                SET send_status = 'cancelled'

                WHERE campaign_id = %s

                AND send_status = 'pending'
                """,
                (rule["child_id"],),
            )

        cur.execute(
            """
            UPDATE marketing_automations

            SET state = 'cancelled',

                paused_at = NULL,

                remaining_steps = '[]'::jsonb

            WHERE id = %s
            """,
            (rule_id,),
        )

        return {
            "state": "cancelled",
        }
