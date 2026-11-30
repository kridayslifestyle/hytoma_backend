
import os

from pathlib import PurePath
from uuid import uuid4

import requests

from fastapi import File, HTTPException, UploadFile

from db import db_connect
from campaigns.content import requirements
from marketing.media_upload import validate_media_content


MAX_FILE = 4 * 1024 * 1024

MEDIA_TYPES = {
    "image/jpeg": "IMAGE",
    "image/png": "IMAGE",
    "video/mp4": "VIDEO",
}


def initialize_automation_media(cur):

    cur.execute("""
        CREATE TABLE IF NOT EXISTS automation_media_assets (
            id TEXT PRIMARY KEY,
            filename TEXT NOT NULL,
            mime TEXT NOT NULL,
            data BYTEA NOT NULL,

            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

            root_source_id BIGINT
                REFERENCES marketing_campaigns(id),

            step_no INTEGER,

            UNIQUE(root_source_id, step_no)
        )
    """)


def upload_automation_media(file: UploadFile = File(...)):

    mime = file.content_type or ""

    filename = PurePath(
        (file.filename or "").replace("\\", "/")
    ).name

    try:

        if mime not in MEDIA_TYPES:
            raise HTTPException(
                422, "Choose JPG, PNG or MP4."
            )

        data = file.file.read(MAX_FILE + 1)

        if not data or len(data) > MAX_FILE:
            raise HTTPException(
                413,
                "Choose a nonempty file up to 4 MB.",
            )

        try:
            validate_media_content(
                filename,
                mime,
                data,
            )

        except ValueError as exc:
            raise HTTPException(
                422, str(exc)
            ) from exc

    finally:

        file.file.close()

    asset_id = str(uuid4())

    with db_connect() as conn, conn.cursor() as cur:

        cur.execute("""
            DELETE FROM automation_media_assets
            WHERE root_source_id IS NULL
            AND created_at < NOW() - INTERVAL '1 day'
        """)

        cur.execute(
            """
            INSERT INTO automation_media_assets (
                id,
                filename,
                mime,
                data
            )
            VALUES (%s, %s, %s, %s)
            """,
            (
                asset_id,
                filename,
                mime,
                data,
            ),
        )

    return {
        "asset_id": asset_id,
        "filename": filename,
    }


def claim_step_media(cur, source_id, steps):

    for i, step in enumerate(steps, 1):

        expected = requirements(
            step["template"]
        )["media_required"]

        asset_id = step.get("media_asset_id")

        if not expected:

            if asset_id:
                raise HTTPException(
                    422,
                    "Text templates cannot have media.",
                )

            continue

        if not asset_id:
            raise HTTPException(
                422,
                f"Upload media for follow-up {i}.",
            )

        cur.execute(
            """
            SELECT mime
            FROM automation_media_assets
            WHERE id = %s
            AND root_source_id IS NULL
            AND created_at >= NOW() - INTERVAL '1 day'
            FOR UPDATE
            """,
            (asset_id,),
        )

        row = cur.fetchone()

        if (
            not row
            or MEDIA_TYPES.get(row["mime"]) != expected
        ):
            raise HTTPException(
                422,
                f"Invalid or expired media for follow-up {i}.",
            )

        cur.execute(
            """
            UPDATE automation_media_assets
            SET root_source_id = %s,
                step_no = %s
            WHERE id = %s
            """,
            (
                source_id,
                i,
                asset_id,
            ),
        )


def prepare_step_media(cur, rule):

    expected = requirements(
        rule["template_snapshot"]
    )["media_required"]

    if not expected:
        return None

    cur.execute(
        """
        SELECT filename, mime, data
        FROM automation_media_assets
        WHERE root_source_id = %s
        AND step_no = %s
        """,
        (
            rule["root_source_id"] or rule["source_id"],
            rule["step_no"],
        ),
    )

    row = cur.fetchone()

    if (
        not row
        or MEDIA_TYPES.get(row["mime"]) != expected
    ):
        raise HTTPException(
            422,
            "Saved automation media unavailable.",
        )

    token = os.getenv("WHATSAPP_ACCESS_TOKEN")

    phone_id = os.getenv(
        "WHATSAPP_PHONE_NUMBER_ID"
    )

    version = os.getenv(
        "WHATSAPP_API_VERSION",
        "v27.0",
    )

    if not token or not phone_id:
        raise HTTPException(
            503,
            "WhatsApp credentials missing.",
        )

    try:

        response = requests.post(
            f"https://graph.facebook.com/{version}/{phone_id}/media",

            headers={
                "Authorization": f"Bearer {token}",
            },

            data={
                "messaging_product": "whatsapp",
                "type": row["mime"],
            },

            files={
                "file": (
                    row["filename"],
                    bytes(row["data"]),
                    row["mime"],
                )
            },

            timeout=60,
        )

        response.raise_for_status()

        media_id = str(response.json()["id"])

        if not media_id.isdigit():
            raise ValueError("Invalid media ID")

    except (
        requests.RequestException,
        ValueError,
        KeyError,
    ) as exc:

        raise HTTPException(
            502,
            "Automation media upload failed.",
        ) from exc

    return {
        **row,
        "media_id": media_id,
        "media_type": expected,
    }


def attach_step_media(cur, child, media):

    if not media:
        return

    cur.execute(
        """
        UPDATE marketing_campaigns

        SET media_id = %s,
            media_type = %s,
            media_filename = %s,
            media_uploaded_at = NOW()

        WHERE id = %s
        """,
        (
            media["media_id"],
            media["media_type"],
            media["filename"],
            child,
        ),
    )

    cur.execute(
        """
        INSERT INTO campaign_media_archive (
            campaign_id,
            media_id,
            mime,
            data
        )
        VALUES (%s, %s, %s, %s)
        """,
        (
            child,
            media["media_id"],
            media["mime"],
            media["data"],
        ),
    )
