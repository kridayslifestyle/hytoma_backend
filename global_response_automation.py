import os
import re
import unicodedata

from typing import Literal

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
)

from pydantic import BaseModel, Field, StrictBool

from psycopg.types.json import Jsonb

from db import db_connect
from auth import require_admin

from global_response_matcher import (
    match_global_response,
    normalize_text,
)

router = APIRouter(
    prefix="/admin/global-response-automations",
    tags=["Global Response Automation"],
    dependencies=[Depends(require_admin)],
)


def global_response_enabled():
    return (
        os.getenv(
            "GLOBAL_RESPONSE_AUTOMATION_ENABLED",
            "false",
        )
        .strip()
        .lower()
        == "true"
    )

def global_response_control_status():

    with db_connect() as conn, conn.cursor() as cur:

        cur.execute(
            """
            SELECT
                paused,
                updated_at

            FROM global_response_controls

            WHERE id = 1
            """
        )

        row = cur.fetchone()

    server_enabled = global_response_enabled()

    paused = row["paused"] if row else True

    return {
        "server_enabled": server_enabled,

        "paused": paused,

        "running": server_enabled and not paused,

        "updated_at": (
            row["updated_at"] if row else None
        ),
    }


def global_response_running():

    return global_response_control_status()["running"]



def initialize_global_response_automation():

    with db_connect() as conn, conn.cursor() as cur:

        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS global_response_rules (

                id BIGSERIAL PRIMARY KEY,

                name TEXT NOT NULL,

                product_category TEXT NOT NULL
                    DEFAULT 'general',

                response_type TEXT NOT NULL
                    DEFAULT 'text',

                match_type TEXT NOT NULL
                    DEFAULT 'phrase',

                keywords JSONB NOT NULL
                    DEFAULT '[]'::jsonb,

                reply TEXT NOT NULL DEFAULT '',

                media_asset_id BIGINT
                    REFERENCES response_media_assets(id)
                    ON DELETE RESTRICT,

                contact_tag TEXT,

                handoff BOOLEAN NOT NULL
                    DEFAULT FALSE,

                salesperson_id BIGINT,

                priority INTEGER NOT NULL
                    DEFAULT 100,

                active BOOLEAN NOT NULL
                    DEFAULT FALSE,

                created_at TIMESTAMPTZ NOT NULL
                    DEFAULT NOW(),

                updated_at TIMESTAMPTZ NOT NULL
                    DEFAULT NOW(),

                CHECK (
                    response_type IN (
                        'text',
                        'document',
                        'video',
                        'image'
                    )
                ),

                CHECK (
                    match_type IN (
                        'exact',
                        'phrase',
                        'smart'
                    )
                ),

                CHECK (
                    jsonb_typeof(keywords) = 'array'
                )

            );

            ALTER TABLE global_response_rules

            ADD COLUMN IF NOT EXISTS
                default_product_response BOOLEAN
                NOT NULL DEFAULT FALSE;


            CREATE UNIQUE INDEX IF NOT EXISTS
                global_response_one_default_per_product_idx

            ON global_response_rules (
                product_category
            )

            WHERE default_product_response = TRUE;

            CREATE INDEX IF NOT EXISTS
                global_response_rules_active_idx

            ON global_response_rules (
                active,
                priority
            );

            CREATE TABLE IF NOT EXISTS global_response_jobs (

                id BIGSERIAL PRIMARY KEY,

                inbound_message_id TEXT NOT NULL UNIQUE
                    REFERENCES inbound_events(message_id),

                phone TEXT NOT NULL,

                rule_id BIGINT NOT NULL
                    REFERENCES global_response_rules(id),

                rule_updated_at TIMESTAMPTZ NOT NULL,

                state TEXT NOT NULL DEFAULT 'pending',

                whatsapp_message_id TEXT UNIQUE,

                error_summary TEXT,

                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

                CHECK (
                    state IN (
                        'pending',
                        'sending',
                        'accepted',
                        'failed',
                        'skipped',
                        'unknown'
                    )
                )

            );

            ALTER TABLE global_response_jobs

            ADD COLUMN IF NOT EXISTS
                rule_name_snapshot TEXT,

            ADD COLUMN IF NOT EXISTS
                response_type_snapshot TEXT,

            ADD COLUMN IF NOT EXISTS
                product_category_snapshot TEXT,

            ADD COLUMN IF NOT EXISTS
                media_filename_snapshot TEXT,

            ADD COLUMN IF NOT EXISTS
                contact_tag_snapshot TEXT,

            ADD COLUMN IF NOT EXISTS
                tag_status TEXT;


            CREATE INDEX IF NOT EXISTS
                global_response_jobs_history_idx

            ON global_response_jobs (
                phone,
                created_at DESC
            );

            CREATE INDEX IF NOT EXISTS
                global_response_jobs_pending_idx

            ON global_response_jobs (
                state,
                created_at
            );

            CREATE INDEX IF NOT EXISTS
                global_response_jobs_phone_idx

            ON global_response_jobs (
                phone,
                rule_id,
                created_at
            );

            """,
            prepare=False,

            
        )

        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS global_response_controls (

                id INTEGER PRIMARY KEY CHECK (id = 1),

                paused BOOLEAN NOT NULL DEFAULT FALSE,

                updated_at TIMESTAMPTZ NOT NULL
                    DEFAULT NOW()

            );

            INSERT INTO global_response_controls (id, paused)

            VALUES (1, FALSE)

            ON CONFLICT (id) DO NOTHING;
            """,
            prepare=False,
        )

        


class GlobalResponseCreate(BaseModel):

    name: str = Field(
        min_length=1,
        max_length=120,
    )

    product_category: str = Field(
        default="general",
        max_length=80,
    )

    response_type: Literal[
        "text",
        "document",
        "video",
        "image",
    ] = "text"

    match_type: Literal[
        "exact",
        "phrase",
        "smart",
    ] = "phrase"

    keywords: list[str] = Field(
        min_length=1,
        max_length=50,
    )

    reply: str = Field(
        default="",
        max_length=4096,
    )

    media_asset_id: int | None = None

    contact_tag: str | None = Field(
        default=None,
        max_length=80,
    )

    handoff: bool = False

    default_product_response: bool = False

    salesperson_id: int | None = None

    priority: int = Field(
        default=100,
        ge=1,
        le=1000,
    )

class GlobalResponseStatus(BaseModel):

    active: bool



class GlobalResponseControlUpdate(BaseModel):

    paused: StrictBool

    confirmed: StrictBool = False


class GlobalResponseTest(BaseModel):

    message: str = Field(
        min_length=1,
        max_length=4096,
    )


def normalize_keyword(value):
    return normalize_text(value)


def validate_global_rule(cur, p, rule_id=None):

    category = p.product_category.strip().lower() or "general"

    if p.default_product_response:

        if category == "general":

            raise HTTPException(
                422,
                "Select a product category for a default response.",
            )

        if p.match_type != "smart":

            raise HTTPException(
                422,
                "Default product responses require Smart matching.",
            )

        cur.execute(
            """
            SELECT id
            FROM global_response_rules

            WHERE product_category = %s

            AND default_product_response = TRUE

            AND id <> %s

            LIMIT 1
            """,
            (category, rule_id or 0),
        )

        if cur.fetchone():

            raise HTTPException(
                409,
                "This product already has a default response.",
            )

    name = p.name.strip()

    if not name:
        raise HTTPException(
            422,
            "Enter a response name.",
        )

    keywords = []

    for raw_keyword in p.keywords:

        keyword = normalize_keyword(raw_keyword)

        if not keyword:
            continue

        if len(keyword) > 150:
            raise HTTPException(
                422,
                "Each keyword must be 150 characters or less.",
            )

        if keyword not in keywords:
            keywords.append(keyword)

    if not keywords:
        raise HTTPException(
            422,
            "Enter at least one valid keyword.",
        )

    reserved = {
        "stop",
        "unsubscribe",
        "opt out",
        "cancel",
        "start",
    }

    if any(k in reserved for k in keywords):
        raise HTTPException(
            422,
            "Reserved control keywords cannot be used.",
        )

    if p.response_type == "text":

        if not p.reply.strip():
            raise HTTPException(
                422,
                "Enter an automatic reply.",
            )

        if p.media_asset_id is not None:
            raise HTTPException(
                422,
                "Text responses cannot contain attachments.",
            )

    else:

        if not p.media_asset_id:
            raise HTTPException(
                422,
                "Select a media attachment.",
            )

        if len(p.reply.strip()) > 1024:
            raise HTTPException(
                422,
                "Media captions must be 1024 characters or less.",
            )

        cur.execute(
            """
            SELECT id, mime

            FROM response_media_assets

            WHERE id = %s
            """,
            (p.media_asset_id,),
        )

        asset = cur.fetchone()

        if not asset:
            raise HTTPException(
                404,
                "Selected attachment was not found.",
            )

        allowed_mimes = {
            "document": {"application/pdf"},
            "video": {"video/mp4"},
            "image": {
                "image/jpeg",
                "image/png",
            },
        }

        if asset["mime"] not in allowed_mimes[p.response_type]:
            raise HTTPException(
                422,
                "Attachment does not match response type.",
            )

    if p.salesperson_id is not None:

        if not p.handoff:
            raise HTTPException(
                422,
                "Enable sales handoff before assigning a salesperson.",
            )

        cur.execute(
            """
            SELECT id

            FROM salespeople

            WHERE id = %s

            AND is_active = TRUE
            """,
            (p.salesperson_id,),
        )

        if not cur.fetchone():
            raise HTTPException(
                422,
                "Select an active salesperson.",
            )

    return keywords


@router.get("")
def list_global_responses():

    with db_connect() as conn, conn.cursor() as cur:

        cur.execute("""
            SELECT
                r.*,

                a.filename AS media_filename,

                a.mime AS media_mime,

                s.name AS salesperson_name

            FROM global_response_rules r

            LEFT JOIN response_media_assets a
                ON a.id = r.media_asset_id

            LEFT JOIN salespeople s
                ON s.id = r.salesperson_id

            ORDER BY
                r.priority ASC,
                r.id DESC
            """)

        rules = cur.fetchall()

        cur.execute("""
            SELECT
                id,
                filename,
                mime

            FROM response_media_assets

            ORDER BY id DESC
            """)

        media_assets = cur.fetchall()

        return {
            "enabled": global_response_enabled(),
            "rules": rules,
            "media_assets": media_assets,
        }

# =====================================================
# GLOBAL RESPONSE ANALYTICS
# =====================================================

@router.get("/analytics")
def global_response_analytics(
    start: date | None = Query(None),
    end: date | None = Query(None),
):

    ist = ZoneInfo("Asia/Kolkata")

    today = datetime.now(ist).date()

    end_date = end or today

    start_date = start or (
        end_date - timedelta(days=29)
    )

    if start_date > end_date:

        raise HTTPException(
            422,
            "Start date cannot be after end date.",
        )

    if end_date > today:

        raise HTTPException(
            422,
            "End date cannot be in the future.",
        )

    if (end_date - start_date).days > 365:

        raise HTTPException(
            422,
            "Select a date range of up to 366 days.",
        )

    start_at = datetime.combine(
        start_date,
        time.min,
        tzinfo=ist,
    )

    # Include the entire selected end date.

    end_at = datetime.combine(
        end_date + timedelta(days=1),
        time.min,
        tzinfo=ist,
    )

    params = (start_at, end_at)

    with db_connect() as conn, conn.cursor() as cur:

        # 1. Overall statistics.

        cur.execute(
            """
            SELECT

                COUNT(*) AS total_enquiries,

                COUNT(DISTINCT phone)
                    AS unique_customers,

                COUNT(*) FILTER (
                    WHERE state = 'accepted'
                ) AS accepted,

                COUNT(*) FILTER (
                    WHERE state = 'failed'
                ) AS failed,

                COUNT(*) FILTER (
                    WHERE state = 'skipped'
                ) AS skipped,

                COUNT(*) FILTER (
                    WHERE state = 'unknown'
                ) AS unknown,

                COUNT(*) FILTER (
                    WHERE state IN ('pending', 'sending')
                ) AS pending,

                COUNT(*) FILTER (
                    WHERE state = 'accepted'
                      AND tag_status = 'applied'
                ) AS tags_applied,

                COUNT(*) FILTER (
                    WHERE state = 'accepted'
                      AND tag_status = 'already_present'
                ) AS tags_already_present,

                COUNT(*) FILTER (
                    WHERE state = 'accepted'
                      AND tag_status = 'failed'
                ) AS tagging_failed

            FROM global_response_jobs

            WHERE created_at >= %s

              AND created_at < %s
            """,
            params,
        )

        summary = cur.fetchone()

        # 2. Product category breakdown.
        # Older jobs use the current rule category
        # when an original snapshot is unavailable.

        cur.execute(
            """
            SELECT

                COALESCE(
                    j.product_category_snapshot,
                    r.product_category,
                    'unknown'
                ) AS product_category,

                COUNT(*) AS enquiries,

                COUNT(DISTINCT j.phone)
                    AS unique_customers,

                COUNT(*) FILTER (
                    WHERE j.state = 'accepted'
                ) AS accepted

            FROM global_response_jobs j

            LEFT JOIN global_response_rules r
                ON r.id = j.rule_id

            WHERE j.created_at >= %s

              AND j.created_at < %s

            GROUP BY 1

            ORDER BY enquiries DESC,
                     product_category ASC
            """,
            params,
        )

        products = cur.fetchall()

        # 3. Accepted response media breakdown.

        cur.execute(
            """
            SELECT

                COALESCE(
                    response_type_snapshot,
                    'unknown'
                ) AS response_type,

                COUNT(*) AS total

            FROM global_response_jobs

            WHERE created_at >= %s

              AND created_at < %s

              AND state = 'accepted'

            GROUP BY 1

            ORDER BY total DESC
            """,
            params,
        )

        response_types = cur.fetchall()

        # 4. Contact tagging results.

        cur.execute(
            """
            SELECT

                COALESCE(
                    tag_status,
                    'not_recorded'
                ) AS tag_status,

                COUNT(*) AS total

            FROM global_response_jobs

            WHERE created_at >= %s

              AND created_at < %s

              AND state = 'accepted'

            GROUP BY 1

            ORDER BY total DESC
            """,
            params,
        )

        tagging = cur.fetchall()

        # 5. Individual workflow performance.

        cur.execute(
            """
            SELECT

                j.rule_id,

                COALESCE(
                    j.rule_name_snapshot,
                    r.name,
                    'Unknown rule'
                ) AS rule_name,

                COUNT(*) AS enquiries,

                COUNT(DISTINCT j.phone)
                    AS unique_customers,

                COUNT(*) FILTER (
                    WHERE j.state = 'accepted'
                ) AS accepted,

                COUNT(*) FILTER (
                    WHERE j.state = 'failed'
                ) AS failed,

                COUNT(*) FILTER (
                    WHERE j.state = 'skipped'
                ) AS skipped,

                COUNT(*) FILTER (
                    WHERE j.state = 'unknown'
                ) AS unknown,

                COUNT(*) FILTER (
                    WHERE j.state IN ('pending', 'sending')
                ) AS pending

            FROM global_response_jobs j

            LEFT JOIN global_response_rules r

                ON r.id = j.rule_id

            WHERE j.created_at >= %s

              AND j.created_at < %s

            GROUP BY 1, 2

            ORDER BY enquiries DESC,
                     j.rule_id ASC
            """,
            params,
        )

        workflows = cur.fetchall()

        # 6. Recent automated response activity.

        cur.execute(
            """
            SELECT

                j.id,

                j.phone,

                c.name AS contact_name,

                e.message_text AS customer_message,

                COALESCE(
                    j.rule_name_snapshot,
                    r.name,
                    'Unknown rule'
                ) AS rule_name,

                j.response_type_snapshot
                    AS response_type,

                j.state,

                j.contact_tag_snapshot
                    AS contact_tag,

                j.tag_status,

                j.created_at

            FROM global_response_jobs j

            LEFT JOIN global_response_rules r

                ON r.id = j.rule_id

            LEFT JOIN contacts c

                ON c.phone = j.phone

            LEFT JOIN inbound_events e

                ON e.message_id = j.inbound_message_id

            WHERE j.created_at >= %s

              AND j.created_at < %s

            ORDER BY j.created_at DESC,
                     j.id DESC

            LIMIT 20
            """,
            params,
        )

        recent_activity = cur.fetchall()

        # 7. Daily enquiry trend.
        # Return days with activity; frontend fills missing days.

        cur.execute(
            """
            SELECT

                (
                    created_at AT TIME ZONE 'Asia/Kolkata'
                )::date AS day,

                COUNT(*) AS enquiries,

                COUNT(*) FILTER (
                    WHERE state = 'accepted'
                ) AS accepted

            FROM global_response_jobs

            WHERE created_at >= %s

              AND created_at < %s

            GROUP BY 1

            ORDER BY day ASC
            """,
            params,
        )

        daily = cur.fetchall()

    total = summary["total_enquiries"]

    accepted = summary["accepted"]

    accepted_rate = round(
        accepted * 100 / total,
        1,
    ) if total else 0

    return {

        "date_range": {
            "start": start_date.isoformat(),
            "end": end_date.isoformat(),
            "timezone": "Asia/Kolkata",
        },

        "summary": {
            **summary,
            "accepted_rate": accepted_rate,
        },

        "products": products,

        "response_types": response_types,

        "tagging": tagging,

        "workflows": workflows,

        "recent_activity": recent_activity,

        "daily": daily,
    }

    

@router.post("/test")
def test_global_response(
    p: GlobalResponseTest,
):

    with db_connect() as conn, conn.cursor() as cur:

        cur.execute("""
            SELECT *
            FROM global_response_rules

            ORDER BY
                priority ASC,
                id ASC
            """)

        rules = cur.fetchall()

    result = match_global_response(
        p.message,
        rules,
        include_inactive=True,
    )

    return {
        "test_mode": True,
        "message": p.message,
        "normalized_message": normalize_text(p.message),
        **result,
    }


@router.post("", status_code=201)
def create_global_response(
    p: GlobalResponseCreate,
):

    with db_connect() as conn, conn.cursor() as cur:

        keywords = validate_global_rule(cur, p)

        cur.execute(
            """
            INSERT INTO global_response_rules (

                name,
                product_category,
                response_type,
                match_type,
                keywords,
                reply,
                media_asset_id,
                contact_tag,
                handoff,
                salesperson_id,
                priority,
                default_product_response,
                active

            )

            VALUES (
                %s, %s, %s, %s,
                %s, %s, %s, %s,
                %s, %s, %s, %s,
                FALSE
            )

            RETURNING
                id,
                name,
                active,
                default_product_response
            """,
            (
                p.name.strip(),
                p.product_category.strip().lower() or "general",
                p.response_type,
                p.match_type,
                Jsonb(keywords),
                p.reply.strip(),
                p.media_asset_id,
                (p.contact_tag or "").strip() or None,
                p.handoff,
                p.salesperson_id,
                p.priority,
                p.default_product_response,
            ),
        )

        return cur.fetchone()


@router.patch("/{rule_id}/status")
def update_global_response_status(
    rule_id: int,
    p: GlobalResponseStatus,
):

    if p.active and not global_response_enabled():

        raise HTTPException(
            403,
            "Global response automation is disabled.",
        )

    with db_connect() as conn, conn.cursor() as cur:

        cur.execute(
            """
            UPDATE global_response_rules

            SET
                active = %s,
                updated_at = NOW()

            WHERE id = %s

            RETURNING
                id,
                name,
                active
            """,
            (
                p.active,
                rule_id,
            ),
        )

        row = cur.fetchone()

        if not row:

            raise HTTPException(
                404,
                "Global response rule not found.",
            )

        return row


@router.get("/controls")
def get_global_response_controls():

    return global_response_control_status()


@router.put("/controls")
def update_global_response_controls(
    p: GlobalResponseControlUpdate,
):

    if not p.confirmed:

        raise HTTPException(
            422,
            "Confirmation is required.",
        )

    if (
        not p.paused
        and not global_response_enabled()
    ):

        raise HTTPException(
            403,
            "Global response automation is disabled on the server.",
        )

    with db_connect() as conn, conn.cursor() as cur:

        cur.execute(
            """
            UPDATE global_response_controls

            SET
                paused = %s,
                updated_at = NOW()

            WHERE id = 1

            RETURNING id
            """,
            (p.paused,),
        )

        if not cur.fetchone():

            raise HTTPException(
                503,
                "Automation controls are unavailable.",
            )

    return global_response_control_status()


@router.put("/{rule_id}")
def edit_global_response(
    rule_id: int,
    p: GlobalResponseCreate,
):

    with db_connect() as conn, conn.cursor() as cur:

        cur.execute(
            """
            SELECT id, active

            FROM global_response_rules

            WHERE id = %s

            FOR UPDATE
            """,
            (rule_id,),
        )

        existing = cur.fetchone()

        if not existing:

            raise HTTPException(
                404,
                "Global response rule not found.",
            )

        if existing["active"]:

            raise HTTPException(
                409,
                "Disable the rule before editing.",
            )

        keywords = validate_global_rule(
            cur,
            p,
            rule_id=rule_id,
        )

        cur.execute(
            """
            UPDATE global_response_rules

            SET
                name = %s,
                product_category = %s,
                response_type = %s,
                match_type = %s,
                keywords = %s,
                reply = %s,
                media_asset_id = %s,
                contact_tag = %s,
                handoff = %s,
                salesperson_id = %s,
                priority = %s,
                default_product_response = %s,
                updated_at = NOW()

            WHERE id = %s

            RETURNING
                id,
                name,
                active,
                default_product_response
            """,
            (
                p.name.strip(),
                p.product_category.strip().lower() or "general",
                p.response_type,
                p.match_type,
                Jsonb(keywords),
                p.reply.strip(),
                p.media_asset_id,
                (p.contact_tag or "").strip() or None,
                p.handoff,
                p.salesperson_id,
                p.priority,
                p.default_product_response,
                rule_id,
            ),
        )

        return cur.fetchone()
