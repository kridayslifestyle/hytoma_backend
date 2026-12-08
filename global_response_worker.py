import os
import re
import logging
from io import BytesIO

import requests

from starlette.datastructures import (
    UploadFile,
    Headers,
)

from db import db_connect

from global_response_automation import (
    global_response_enabled,
)

from global_response_matcher import (
    match_global_response,
)

from marketing_inbox.actions import (
    customer_send_guard,
    send_whatsapp_payload,
    upload,
    read_file,
    KINDS,
)


logger = logging.getLogger("hytoma")


def pilot_allowed(phone):

    numbers = {
        re.sub(r"\D", "", value)
        for value in re.split(
            r"[,;\s]+",
            os.getenv(
                "GLOBAL_RESPONSE_TEST_NUMBERS",
                "",
            ),
        )
        if value.strip()
    }

    normalized_phone = re.sub(
        r"\D",
        "",
        phone,
    )

    return normalized_phone in numbers


def enqueue_global_response(
    cur,
    event,
    lead,
):

    if not global_response_enabled():
        return False

    phone = event["phone"]

    if not pilot_allowed(phone):
        return False

    if lead and (
        lead.get("bot_paused")
        or lead.get("status") == "opted_out"
    ):
        return False

    # A global response is an inbound
    # service reply, not a marketing send.

    cur.execute(
        """
        SELECT 1
        FROM contacts

        WHERE phone = %s

        AND (
            archived_at IS NOT NULL
            OR consent_status = 'opted_out'
        )

        LIMIT 1
        """,
        (phone,),
    )

    if cur.fetchone():
        return False

    cur.execute(
        """
        SELECT *

        FROM global_response_rules

        WHERE active = TRUE

        ORDER BY
            priority ASC,
            id ASC
        """
    )

    rules = cur.fetchall()

    result = match_global_response(
        event["message_text"],
        rules,
    )

    if not result.get("matched"):
        return False

    rule_id = result["rule_id"]

    rule = next(
        r for r in rules
        if r["id"] == rule_id
    )

    cur.execute(
        """
        INSERT INTO global_response_jobs (
            inbound_message_id,
            phone,
            rule_id,
            rule_updated_at
        )

        VALUES (%s, %s, %s, %s)

        ON CONFLICT (inbound_message_id)
        DO NOTHING
        """,
        (
            event["message_id"],
            phone,
            rule_id,
            rule["updated_at"],
        ),
    )

    return True


def finish_global_job(
    job_id,
    state,
    reason=None,
    wamid=None,
):

    with db_connect() as conn:
        with conn.cursor() as cur:

            cur.execute(
                """
                UPDATE global_response_jobs

                SET
                    state = %s,
                    error_summary = %s,
                    whatsapp_message_id = %s,
                    updated_at = NOW()

                WHERE id = %s

                AND state = 'sending'
                """,
                (
                    state,
                    reason,
                    wamid,
                    job_id,
                ),
            )


def global_block_reason(cur, job):

    if not global_response_enabled():
        return "automation_disabled"

    if not pilot_allowed(job["phone"]):
        return "not_in_test_allowlist"

    if re.fullmatch(
        r"120255501[0-9]{2}",
        job["phone"],
    ):
        return "reserved_test_number"

    cur.execute(
        """
        SELECT
            status,
            bot_paused

        FROM leads

        WHERE phone = %s
        """,
        (job["phone"],),
    )

    lead = cur.fetchone()

    if lead:

        if lead["bot_paused"]:
            return "bot_paused"

        if lead["status"] == "opted_out":
            return "lead_opted_out"

    cur.execute(
        """
        SELECT 1

        FROM contacts

        WHERE phone = %s

        AND (
            archived_at IS NOT NULL
            OR consent_status = 'opted_out'
        )

        LIMIT 1
        """,
        (job["phone"],),
    )

    if cur.fetchone():
        return "contact_blocked"

    cur.execute(
        """
        SELECT (
            message_at IS NOT NULL

            AND LEAST(
                created_at,
                message_at
            ) + INTERVAL '24 hours'
                > NOW() + INTERVAL '60 seconds'

            AND message_at
                <= NOW() + INTERVAL '5 minutes'

            AND created_at
                > NOW() - INTERVAL '10 minutes'

        ) AS eligible

        FROM inbound_events

        WHERE message_id = %s
        """,
        (job["inbound_message_id"],),
    )

    event = cur.fetchone()

    if not event or event["eligible"] is not True:
        return "reply_window_or_job_expired"

    cur.execute(
        """
        SELECT 1

        FROM global_response_jobs

        WHERE phone = %s

        AND state = 'unknown'

        AND id <> %s

        LIMIT 1
        """,
        (
            job["phone"],
            job["id"],
        ),
    )

    if cur.fetchone():
        return "previous_send_uncertain"

    cur.execute(
        """
        SELECT 1

        FROM global_response_jobs

        WHERE phone = %s

        AND rule_id = %s

        AND id <> %s

        AND state = 'accepted'

        AND updated_at >
            NOW() - INTERVAL '2 minutes'

        LIMIT 1
        """,
        (
            job["phone"],
            job["rule_id"],
            job["id"],
        ),
    )

    if cur.fetchone():
        return "response_cooldown"

    return None


def record_global_acceptance(job, rule, wamid):

    with db_connect() as conn, conn.cursor() as cur:

        cur.execute(
            """
            UPDATE global_response_jobs

            SET
                state = 'accepted',
                error_summary = NULL,
                whatsapp_message_id = %s,

                rule_name_snapshot = %s,
                response_type_snapshot = %s,
                product_category_snapshot = %s,
                media_filename_snapshot = %s,
                contact_tag_snapshot = %s,

                tag_status = 'pending',

                updated_at = NOW()

            WHERE id = %s

              AND state = 'sending'

            RETURNING id
            """,
            (
                wamid,
                rule["name"],
                rule["response_type"],
                rule["product_category"],
                rule.get("filename"),
                rule.get("contact_tag"),
                job["id"],
            ),
        )

        return bool(cur.fetchone())


def apply_global_contact_tag(job, rule):

    phone = job["phone"]

    tag = (rule.get("contact_tag") or "").strip()

    with db_connect() as conn, conn.cursor() as cur:

        # Recheck opt-out status before changing CRM data.

        cur.execute(
            """
            SELECT 1

            FROM leads

            WHERE phone = %s

              AND status = 'opted_out'

            LIMIT 1
            """,
            (phone,),
        )

        blocked = bool(cur.fetchone())

        if not blocked:

            # Create a contact if one does not already exist.
            # This does NOT grant marketing consent.

            cur.execute(
                """
                INSERT INTO contacts (
                    phone,
                    source,
                    contact_type,
                    consent_status
                )

                VALUES (
                    %s,
                    'crm',
                    'unclassified',
                    'pending'
                )

                ON CONFLICT (phone)

                DO NOTHING
                """,
                (phone,),
            )

            cur.execute(
                """
                SELECT
                    id,
                    tags,
                    consent_status,
                    archived_at

                FROM contacts

                WHERE phone = %s

                FOR UPDATE
                """,
                (phone,),
            )

            contact = cur.fetchone()

        else:

            contact = None

        if (
            not contact
            or contact["archived_at"]
            or contact["consent_status"] == "opted_out"
        ):

            tag_status = "contact_blocked"

        elif not tag:

            tag_status = "not_configured"

        elif len(tag) > 80 or "," in tag:

            tag_status = "invalid_tag"

        else:

            existing_tags = contact["tags"] or []

            if any(
                value.casefold() == tag.casefold()
                for value in existing_tags
            ):

                tag_status = "already_present"

            elif len(existing_tags) >= 20:

                tag_status = "tag_limit_reached"

            else:

                cur.execute(
                    """
                    UPDATE contacts

                    SET
                        tags = array_append(tags, %s),
                        updated_at = NOW()

                    WHERE id = %s
                    """,
                    (
                        tag,
                        contact["id"],
                    ),
                )

                tag_status = "applied"

        cur.execute(
            """
            UPDATE global_response_jobs

            SET tag_status = %s

            WHERE id = %s

              AND state = 'accepted'
            """,
            (
                tag_status,
                job["id"],
            ),
        )

    return tag_status


def process_global_response_once():

    if not global_response_enabled():
        return False

    # 1. Reserve one pending job.

    with db_connect() as conn:
        with conn.cursor() as cur:

            cur.execute(
                """
                SELECT *

                FROM global_response_jobs

                WHERE state = 'pending'

                ORDER BY
                    created_at,
                    id

                FOR UPDATE SKIP LOCKED

                LIMIT 1
                """
            )

            job = cur.fetchone()

            if not job:
                return False

            cur.execute(
                """
                UPDATE global_response_jobs

                SET
                    state = 'sending',
                    updated_at = NOW()

                WHERE id = %s
                """,
                (job["id"],),
            )

    job_id = job["id"]

    # 2. Coordinate with manual admin replies.

    try:

        with customer_send_guard(job["phone"]):

            with db_connect() as conn:
                with conn.cursor() as cur:

                    reason = global_block_reason(
                        cur,
                        job,
                    )

                    cur.execute(
                        """
                        SELECT
                            r.*,
                            a.filename,
                            a.mime,
                            a.content

                        FROM global_response_rules r

                        LEFT JOIN response_media_assets a

                            ON a.id = r.media_asset_id

                        WHERE r.id = %s
                        """,
                        (job["rule_id"],),
                    )

                    rule = cur.fetchone()

            if reason:

                finish_global_job(
                    job_id,
                    "skipped",
                    reason,
                )

                return True

            if (
                not rule
                or not rule["active"]
                or rule["updated_at"]
                != job["rule_updated_at"]
            ):

                finish_global_job(
                    job_id,
                    "skipped",
                    "rule_disabled_or_changed",
                )

                return True

            kind = rule["response_type"]
            body = rule["reply"].strip()

            payload = {
                "messaging_product": "whatsapp",
                "to": job["phone"],
                "type": kind,
            }

            # 3. Prepare the response.

            if kind == "text":

                if not body or len(body) > 4096:
                    raise ValueError(
                        "Invalid text response"
                    )

                payload["text"] = {
                    "body": body,
                    "preview_url": False,
                }

            elif kind in {
                "document",
                "image",
                "video",
            }:

                if (
                    not rule["content"]
                    or len(body) > 1024
                ):
                    raise ValueError(
                        "Invalid media response"
                    )

                attachment = UploadFile(
                    file=BytesIO(
                        bytes(rule["content"])
                    ),
                    filename=rule["filename"],
                    headers=Headers({
                        "content-type": rule["mime"],
                    }),
                )

                name, mime, data = read_file(
                    attachment
                )

                if KINDS.get(mime) != kind:
                    raise ValueError(
                        "Attachment type mismatch"
                    )

                media_id = upload(
                    name,
                    mime,
                    data,
                )

                payload[kind] = {
                    "id": media_id,
                }

                if body:

                    payload[kind]["caption"] = body

                if kind == "document":

                    payload[kind]["filename"] = name

            else:

                raise ValueError(
                    "Unsupported response type"
                )

            # 4. Recheck eligibility immediately
            # before the final Meta send.

            with db_connect() as conn:
                with conn.cursor() as cur:

                    reason = global_block_reason(
                        cur,
                        job,
                    )

                    cur.execute(
                        """
                        SELECT 1

                        FROM global_response_rules

                        WHERE id = %s

                        AND active = TRUE

                        AND updated_at = %s
                        """,
                        (
                            job["rule_id"],
                            job["rule_updated_at"],
                        ),
                    )

                    rule_valid = bool(cur.fetchone())

            if reason or not rule_valid:

                finish_global_job(
                    job_id,
                    "skipped",
                    reason or "rule_changed",
                )

                return True

            # 5. Send exactly one API request.
            # Do not automatically retry
            # uncertain message sends.

            try:

                result = send_whatsapp_payload(
                    payload
                )

                wamid = result["messages"][0]["id"]

                if not wamid:

                    raise RuntimeError(
                        "Missing WhatsApp message ID"
                    )

            except Exception as exc:

                rejected = (
                    isinstance(
                        exc,
                        requests.HTTPError,
                    )
                    and exc.response is not None
                    and 400
                    <= exc.response.status_code
                    < 500
                )

                            # 6. Record Meta acceptance.

                recorded = record_global_acceptance(
                    job,
                    rule,
                    wamid,
                )

                if not recorded:

                    logger.warning(
                        "Accepted response requires review: job=%s",
                        job_id,
                    )

                    return True

                logger.info(
                    "Global response accepted: job=%s rule=%s",
                    job_id,
                    job["rule_id"],
                )

            # 7. Apply CRM tag separately.
            # Never retry a successful WhatsApp send
            # just because CRM tagging fails.

                try:

                    tag_status = apply_global_contact_tag(
                        job,
                        rule,
                    )

                    logger.info(
                        "Global response tagging: job=%s status=%s",
                        job_id,
                        tag_status,
                    )

                except Exception:

                    logger.exception(
                        "Global response tagging failed: job=%s",
                        job_id,
                    )

                    try:

                        with db_connect() as conn, conn.cursor() as cur:

                            cur.execute(
                                """
                                UPDATE global_response_jobs

                                SET tag_status = 'failed'

                                WHERE id = %s

                                AND state = 'accepted'
                                """,
                                (job_id,),
                            )

                    except Exception:

                        logger.exception(
                            "Unable to record tagging failure: job=%s",
                            job_id,
                        )

                return True

            # 6. Record Meta acceptance.

            finish_global_job(
                job_id,
                "accepted",
                wamid=wamid,
            )

            logger.info(
                "Global response accepted: "
                "job=%s rule=%s",
                job_id,
                job["rule_id"],
            )

            return True

    except Exception:

        logger.exception(
            "Global response processing error: "
            "job=%s",
            job_id,
        )

        # Conservative handling: if processing
        # stopped unexpectedly, never resend
        # the same job automatically.

        finish_global_job(
            job_id,
            "unknown",
            "processing_requires_review",
        )

        return True


def recover_stale_global_jobs():

    with db_connect() as conn:
        with conn.cursor() as cur:

            cur.execute(
                """
                UPDATE global_response_jobs

                SET
                    state = 'unknown',
                    error_summary =
                        'Abandoned send requires review',
                    updated_at = NOW()

                WHERE state = 'sending'

                AND updated_at <
                    NOW() - INTERVAL '10 minutes'
                """
            )

            return cur.rowcount