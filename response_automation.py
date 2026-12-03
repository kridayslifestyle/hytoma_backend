import os
from io import BytesIO
from hashlib import sha256
from starlette.datastructures import Headers
from uuid import NAMESPACE_URL, uuid5

from fastapi import APIRouter, Depends, HTTPException, File, UploadFile
from pydantic import BaseModel, Field

from auth import require_admin
from db import db_connect
from contacts.consent import OPT_OUT_COMMANDS
from campaigns.bulk import allowed_numbers

from marketing_inbox.actions import (
    send,
    target,
    create_lead,
    LeadRequest,
    read_file,
    KINDS,
)

router = APIRouter(
    prefix="/admin/response-automations",
    tags=["Response Automation"],
    dependencies=[Depends(require_admin)],
)


def enabled():
    return os.getenv("RESPONSE_AUTOMATION_ENABLED", "").lower() == "true"


def normalize(value):
    return " ".join((value or "").casefold().split()).rstrip(".!")


def initialize_response_automation():

    with db_connect() as conn, conn.cursor() as cur:

        cur.execute(
            """

            ALTER TABLE response_rules
                ADD COLUMN IF NOT EXISTS contact_tag TEXT;
            
            CREATE TABLE IF NOT EXISTS response_media_assets (
                id BIGSERIAL PRIMARY KEY,
                filename TEXT NOT NULL,
                mime TEXT NOT NULL,
                content BYTEA NOT NULL,
                digest TEXT NOT NULL,
                UNIQUE(filename, mime, digest)
            );

            ALTER TABLE response_rules
            ADD COLUMN IF NOT EXISTS media_asset_id
            BIGINT REFERENCES response_media_assets(id);


            CREATE TABLE IF NOT EXISTS response_rules (
                id BIGSERIAL PRIMARY KEY,
                

                campaign_id BIGINT NOT NULL
                    REFERENCES marketing_campaigns(id),

                keyword TEXT NOT NULL,
                reply TEXT NOT NULL,

                handoff BOOLEAN NOT NULL DEFAULT FALSE,

                salesperson_id BIGINT,

                active BOOLEAN NOT NULL DEFAULT TRUE,

                UNIQUE(campaign_id, keyword)
            );

            CREATE TABLE IF NOT EXISTS response_jobs (
                message_id TEXT PRIMARY KEY
                    REFERENCES marketing_replies(message_id),

                rule_id BIGINT NOT NULL
                    REFERENCES response_rules(id),

                contact_id BIGINT NOT NULL
                    REFERENCES contacts(id),

                state TEXT NOT NULL DEFAULT 'pending',

                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

                UNIQUE(rule_id, contact_id)
            );

            
        """,
            prepare=False,
        )


class Rule(BaseModel):
    campaign_id: int = Field(gt=0)
    keyword: str = Field(min_length=1, max_length=80)
    reply: str = Field(default="", max_length=1000)
    handoff: bool = False
    salesperson_id: int | None = Field(default=None, gt=0)
    contact_tag: str = Field(default="", max_length=80)
    media_asset_id: int | None = Field(default=None, gt=0)


@router.post("/media", status_code=201)
def upload_response_media(file: UploadFile = File(...)):
    name, mime, content = read_file(file)

    digest = sha256(content).hexdigest()

    with db_connect() as conn, conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO response_media_assets
                (filename, mime, content, digest)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (filename, mime, digest)
            DO UPDATE SET digest = EXCLUDED.digest
            RETURNING id, filename, mime
            """,
            (name, mime, content, digest),
        )

        return cur.fetchone()


def validate_reply(cur, p):
    if not p.media_asset_id:
        if not p.reply.strip():
            raise HTTPException(422, "Enter a text reply.")
        return

    cur.execute(
        """
        SELECT mime
        FROM response_media_assets
        WHERE id = %s
        """,
        (p.media_asset_id,),
    )

    asset = cur.fetchone()

    if not asset or asset["mime"] not in KINDS:
        raise HTTPException(422, "Choose a valid attachment.")


@router.get("")
def list_rules():
    with db_connect() as conn, conn.cursor() as cur:

        cur.execute(
            """
            SELECT
                r.*,
                c.name AS campaign_name,
                a.filename AS media_filename,
                a.mime AS media_mime,
                (
                    SELECT COUNT(*)
                    FROM response_jobs j
                    WHERE j.rule_id = r.id
                    AND j.state = 'accepted'
                ) AS accepted

            FROM response_rules r

            JOIN marketing_campaigns c
                ON c.id = r.campaign_id

            LEFT JOIN response_media_assets a
                ON a.id = r.media_asset_id

            ORDER BY r.id DESC
            """
        )

        rules = cur.fetchall()

        cur.execute(
            """
            SELECT
                id,
                name,
                template_snapshot

            FROM marketing_campaigns

            WHERE status = 'completed'

            ORDER BY id DESC
            LIMIT 200
            """
        )

        campaigns = []

        for campaign in cur.fetchall():

            snapshot = campaign.get(
                "template_snapshot"
            ) or {}

            labels = []

            for component in snapshot.get(
                "components", []
            ):

                if component.get("type") != "BUTTONS":
                    continue

                for button in component.get(
                    "buttons", []
                ):

                    label = button.get("text")

                    if (
                        button.get("type") == "QUICK_REPLY"
                        and isinstance(label, str)
                        and label.strip()
                    ):
                        labels.append(label.strip())

            campaigns.append({
                "id": campaign["id"],
                "name": campaign["name"],
                "quick_replies": labels,
            })

        # Retrieve previously uploaded attachments

        cur.execute(
            """
            SELECT
                id,
                filename,
                mime

            FROM response_media_assets

            ORDER BY id DESC
            """
        )

        media_assets = cur.fetchall()

        return {
            "enabled": enabled(),
            "rules": rules,
            "campaigns": campaigns,
            "media_assets": media_assets,
        }


@router.post("", status_code=201)
def add_rule(p: Rule):
    key = normalize(p.keyword)

    if not key or key in OPT_OUT_COMMANDS:
        raise HTTPException(422, "Invalid keyword.")

    if p.salesperson_id and not p.handoff:
        raise HTTPException(422, "Enable lead handoff first.")

    with db_connect() as conn, conn.cursor() as cur:

        cur.execute(
            """
            SELECT 1
            FROM marketing_campaigns
            WHERE id = %s AND status = 'completed'
            """,
            (p.campaign_id,),
        )

        if not cur.fetchone():
            raise HTTPException(422, "Choose a completed campaign.")

        if p.salesperson_id:
            cur.execute(
                """
                SELECT 1 FROM salespeople
                WHERE id = %s AND is_active
                """,
                (p.salesperson_id,),
            )

            if not cur.fetchone():
                raise HTTPException(
                    422,
                    "Choose an active salesperson.",
                )

        validate_reply(cur, p)

        cur.execute(
            """
            INSERT INTO response_rules (
                campaign_id,
                keyword,
                reply,
                handoff,
                salesperson_id,
                contact_tag,
                media_asset_id
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (campaign_id, keyword)
            DO NOTHING
            RETURNING
                id,
                campaign_id,
                keyword,
                contact_tag,
                active,
                media_asset_id
            """,
            (
                p.campaign_id,
                key,
                p.reply.strip(),
                p.handoff,
                p.salesperson_id,
                p.contact_tag.strip() or None,
                p.media_asset_id,
            ),
        )

        result = cur.fetchone()

        if not result:
            raise HTTPException(
                409,
                "Keyword already exists for this campaign.",
            )

        return result


@router.put("/{rule_id}")
def edit_rule(rule_id: int, p: Rule):

    if p.salesperson_id and not p.handoff:
        raise HTTPException(422, "Enable lead handoff first.")

    with db_connect() as conn, conn.cursor() as cur:

        cur.execute(
            """
            SELECT *
            FROM response_rules
            WHERE id = %s
            FOR UPDATE
            """,
            (rule_id,),
        )

        row = cur.fetchone()

        if not row:
            raise HTTPException(404, "Rule not found.")

        if row["active"]:
            raise HTTPException(
                409,
                "Disable the rule before editing.",
            )

        if row["campaign_id"] != p.campaign_id or row["keyword"] != normalize(
            p.keyword
        ):
            raise HTTPException(
                422,
                "Campaign and keyword cannot be changed.",
            )

        cur.execute(
            """
            SELECT 1
            FROM response_jobs
            WHERE rule_id = %s
            AND state IN ('pending', 'sending')
            LIMIT 1
            """,
            (rule_id,),
        )

        if cur.fetchone():
            raise HTTPException(
                409,
                "A response is still being processed.",
            )

        if p.salesperson_id:
            cur.execute(
                """
                SELECT 1
                FROM salespeople
                WHERE id = %s AND is_active
                """,
                (p.salesperson_id,),
            )

            if not cur.fetchone():
                raise HTTPException(
                    422,
                    "Choose an active salesperson.",
                )

        validate_reply(cur, p)

        cur.execute(
            """
            UPDATE response_rules
            SET reply = %s,
                handoff = %s,
                salesperson_id = %s,
                contact_tag = %s,
                media_asset_id = %s
            WHERE id = %s
            """,
            (
                p.reply.strip(),
                p.handoff,
                p.salesperson_id,
                p.contact_tag.strip() or None,
                p.media_asset_id,
                rule_id,
            ),
        )

    return {"id": rule_id}


def apply_response_tag(contact_id, tag):

    if not tag:
        return

    with db_connect() as conn, conn.cursor() as cur:

        cur.execute(
            """
            UPDATE contacts

            SET
                tags = array_append(tags, %s),
                updated_at = NOW()

            WHERE id = %s

            AND archived_at IS NULL

            AND consent_status = 'opted_in'

            AND cardinality(tags) < 20

            AND NOT EXISTS (

                SELECT 1

                FROM unnest(tags) AS t

                WHERE lower(t) = lower(%s)

            )

        """,
            (
                tag,
                contact_id,
                tag,
            ),
        )


class Toggle(BaseModel):
    active: bool


@router.patch("/{rule_id}")
def toggle(rule_id: int, p: Toggle):

    with db_connect() as conn, conn.cursor() as cur:

        cur.execute(
            """
            UPDATE response_rules

            SET active = %s

            WHERE id = %s

            RETURNING id
        """,
            (p.active, rule_id),
        )

        if not cur.fetchone():
            raise HTTPException(
                404,
                "Rule not found.",
            )

        if not p.active:

            cur.execute(
                """
                UPDATE response_jobs

                SET state = 'skipped'

                WHERE rule_id = %s
                AND state = 'pending'
            """,
                (rule_id,),
            )

    return {"active": p.active}


def enqueue_response(
    cur,
    message_id,
    phone,
    message_text,
    display_text,
):

    # Internal testing only.

    if not enabled() or phone not in allowed_numbers():
        return

    keys = {
        normalize(message_text),
        normalize(display_text),
    }

    # Opt-out commands always take priority.

    if keys.intersection(OPT_OUT_COMMANDS):
        return

    cur.execute(
        """
        INSERT INTO response_jobs (
            message_id,
            rule_id,
            contact_id
        )

        SELECT
            m.message_id,
            r.id,
            m.contact_id

        FROM marketing_replies m

        JOIN response_rules r
            ON r.campaign_id = m.campaign_id

        JOIN contacts c
            ON c.id = m.contact_id

        WHERE m.message_id = %s
        AND r.active
        AND r.keyword = ANY(%s)
        AND c.consent_status = 'opted_in'
        AND c.archived_at IS NULL

        ORDER BY r.id

        LIMIT 1

        ON CONFLICT DO NOTHING
    """,
        (message_id, list(keys)),
    )


def process_response_once():

    if not enabled():
        return False

    with db_connect() as conn, conn.cursor() as cur:

        cur.execute("""
            SELECT
                j.*,
                r.reply,
                r.handoff,
                r.salesperson_id,
                r.contact_tag,
                c.phone,
                r.media_asset_id,

                LEAST(
                    e.created_at,
                    COALESCE(e.message_at, e.created_at)
                ) > NOW() - INTERVAL '10 minutes'
                    AS fresh

            FROM response_jobs j

            JOIN response_rules r
                ON r.id = j.rule_id

            JOIN contacts c
                ON c.id = j.contact_id

            JOIN inbound_events e
                ON e.message_id = j.message_id

            WHERE j.state = 'pending'

            ORDER BY j.created_at

            FOR UPDATE OF j SKIP LOCKED

            LIMIT 1
        """)

        job = cur.fetchone()

        if not job:
            return False

        cur.execute(
            """
            UPDATE response_jobs

            SET state = 'sending'

            WHERE message_id = %s
        """,
            (job["message_id"],),
        )

    state = "skipped"

    try:

        with db_connect() as conn, conn.cursor() as cur:

            row = target(cur, job["contact_id"])

            cur.execute(
                """
                SELECT active
                FROM response_rules
                WHERE id = %s
            """,
                (job["rule_id"],),
            )

            active = cur.fetchone()["active"]

            cur.execute(
                """
                SELECT bot_paused
                FROM leads
                WHERE phone = %s
            """,
                (job["phone"],),
            )

            lead = cur.fetchone()

        if (
            enabled()
            and active
            and job["fresh"]
            and job["phone"] in allowed_numbers()
            and row["consent_status"] == "opted_in"
            and not row["archived_at"]
            and row["lead_status"] != "opted_out"
            and not (lead and lead["bot_paused"])
        ):

            kind = "text"
            attachment = None

            if job["media_asset_id"]:
                with db_connect() as conn, conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT filename, mime, content
                        FROM response_media_assets
                        WHERE id = %s
                        """,
                        (job["media_asset_id"],),
                    )

                    asset = cur.fetchone()

                if not asset or asset["mime"] not in KINDS:
                    raise ValueError("Response attachment missing.")

                kind = KINDS[asset["mime"]]

                attachment = UploadFile(
                    file=BytesIO(bytes(asset["content"])),
                    filename=asset["filename"],
                    headers=Headers({"content-type": asset["mime"]}),
                )

            try:
                result = send(
                    job["contact_id"],
                    request_id=uuid5(
                        NAMESPACE_URL,
                        "hytoma-response:" + job["message_id"],
                    ),
                    kind=kind,
                    body=job["reply"],
                    template_id="",
                    values="{}",
                    file=attachment,
                )
            finally:
                if attachment:
                    attachment.file.close()

            state = result["status"]

            if state == "accepted":

                apply_response_tag(
                    job["contact_id"],
                    job["contact_tag"],
                )

            if state == "accepted" and job["handoff"]:

                create_lead(
                    job["contact_id"],
                    LeadRequest(salesperson_id=None),
                )

                with db_connect() as conn, conn.cursor() as cur:

                    cur.execute(
                        """
                        UPDATE leads

                        SET needs_admin_followup = TRUE,
                            updated_at = NOW()

                        WHERE phone = %s
                        AND status <> 'opted_out'
                    """,
                        (job["phone"],),
                    )

                    if job["salesperson_id"]:

                        cur.execute(
                            """
                            UPDATE leads

                            SET assigned_salesperson = s.name,
                                sales_status = 'assigned',
                                assigned_at = NOW(),
                                updated_at = NOW()

                            FROM salespeople s

                            WHERE leads.phone = %s
                            AND leads.status <> 'opted_out'
                            AND leads.assigned_salesperson IS NULL
                            AND s.id = %s
                            AND s.is_active
                        """,
                            (
                                job["phone"],
                                job["salesperson_id"],
                            ),
                        )

    except Exception:

        # Never automatically retry an uncertain send.

        if state != "accepted":
            state = "review"

    with db_connect() as conn, conn.cursor() as cur:

        cur.execute(
            """
            UPDATE response_jobs

            SET state = %s

            WHERE message_id = %s
        """,
            (state, job["message_id"]),
        )

    return True
