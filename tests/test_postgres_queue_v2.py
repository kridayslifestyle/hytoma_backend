
"""HYTOMA V2 PostgreSQL queue integration tests.

Only uses the verified local Docker database.
All WhatsApp API calls are mocked.
"""

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from unittest.mock import patch

import db
from test_postgres_v2 import verified_test_url


PHONE = "919999999970"

EVENT_A = "hytoma_v2_queue_test_a"
EVENT_B = "hytoma_v2_queue_test_b"
EVENT_C = "hytoma_v2_queue_test_c"
EVENT_D = "hytoma_v2_queue_test_d"

EVENTS = (EVENT_A, EVENT_B, EVENT_C, EVENT_D)


def setup_test_data(connect):
    with connect() as conn:
        with conn.cursor() as cur:
            # Remove only our own previous test records.
            cur.execute(
                """
                DELETE FROM bot_outbound_requests
                WHERE inbound_message_id = ANY(%s)
                """,
                (list(EVENTS),),
            )

            cur.execute(
                """
                DELETE FROM inbound_events
                WHERE message_id = ANY(%s)
                """,
                (list(EVENTS),),
            )

            cur.execute(
                """
                DELETE FROM chat_messages
                WHERE phone = %s
                """,
                (PHONE,),
            )

            cur.execute(
                """
                DELETE FROM leads
                WHERE phone = %s
                """,
                (PHONE,),
            )

            cur.execute(
                """
                INSERT INTO leads (
                    phone, step, status, flow_version
                )
                VALUES (
                    %s, 'v2_project_type', 'screening', 2
                )
                """,
                (PHONE,),
            )

            for event_id in EVENTS:
                cur.execute(
                    """
                    INSERT INTO inbound_events (
                        message_id, phone, message_text
                    )
                    VALUES (%s, %s, %s)
                    """,
                    (event_id, PHONE, "Test message"),
                )


def add_job(connect, event_id, status, minutes_ago):
    response = {
        "type": "text",
        "body": f"Test response for {event_id}",
    }

    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO bot_outbound_requests (
                    inbound_message_id,
                    phone,
                    response_payload,
                    status,
                    created_at,
                    updated_at
                )
                VALUES (
                    %s,
                    %s,
                    %s,
                    %s,
                    NOW() - (%s * INTERVAL '1 minute'),
                    NOW() - (%s * INTERVAL '1 minute')
                )
                """,
                (
                    event_id,
                    PHONE,
                    Jsonb(response),
                    status,
                    minutes_ago,
                    minutes_ago,
                ),
            )


def get_job_status(connect, event_id):
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT status
                FROM bot_outbound_requests
                WHERE inbound_message_id = %s
                """,
                (event_id,),
            )
            return cur.fetchone()["status"]


def test_queue_ordering(connect):
    # Earlier unresolved job.
    add_job(connect, EVENT_A, "unknown", 4)

    # Later pending job.
    add_job(connect, EVENT_B, "pending", 3)

    sent = []

    def fake_sender(phone, response):
        sent.append(response["body"])
        return {
            "messages": [{"id": "fake_queue_v2_message_b"}]
        }

    with patch.object(
        db,
        "send_qualification_reply",
        side_effect=fake_sender,
    ):
        # Job B must remain blocked by earlier job A.
        result = db.process_next_bot_outbound()

        assert result is False
        assert not sent
        assert get_job_status(connect, EVENT_B) == "pending"

        print("PASS: Later job blocked by earlier unknown job")

        # Simulate an administrator resolving job A.
        with connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE bot_outbound_requests
                    SET status = 'accepted',
                        updated_at = NOW()
                    WHERE inbound_message_id = %s
                    """,
                    (EVENT_A,),
                )

        # Now job B becomes eligible.
        result = db.process_next_bot_outbound()

        assert result is True
        assert len(sent) == 1
        assert get_job_status(connect, EVENT_B) == "accepted"

    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT COUNT(*) AS total
                FROM chat_messages
                WHERE whatsapp_message_id =
                    'fake_queue_v2_message_b'
                """
            )

            assert cur.fetchone()["total"] == 1

    print("PASS: Later job processed after blocker resolved")
    print("PASS: Accepted message saved in PostgreSQL")


def test_stale_recovery(connect):
    # Simulate an abandoned send from 15 minutes ago.
    add_job(connect, EVENT_C, "sending", 15)

    # Another queued message from the same customer.
    add_job(connect, EVENT_D, "pending", 1)

    recovered = db.mark_stale_bot_outbounds_unknown()

    assert recovered >= 1
    assert get_job_status(connect, EVENT_C) == "unknown"

    sent = []

    def fake_sender(phone, response):
        sent.append(response)
        raise AssertionError(
            "Blocked job must never reach Meta"
        )

    with patch.object(
        db,
        "send_qualification_reply",
        side_effect=fake_sender,
    ):
        result = db.process_next_bot_outbound()

    assert result is False
    assert not sent
    assert get_job_status(connect, EVENT_D) == "pending"

    print("PASS: Stale sending job marked unknown")
    print("PASS: Later job remains blocked")
    print("PASS: No WhatsApp send after uncertain recovery")


def cleanup(connect):
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                DELETE FROM bot_outbound_requests
                WHERE inbound_message_id = ANY(%s)
                """,
                (list(EVENTS),),
            )

            cur.execute(
                """
                DELETE FROM inbound_events
                WHERE message_id = ANY(%s)
                """,
                (list(EVENTS),),
            )

            cur.execute(
                """
                DELETE FROM chat_messages
                WHERE phone = %s
                """,
                (PHONE,),
            )

            cur.execute(
                """
                DELETE FROM leads
                WHERE phone = %s
                """,
                (PHONE,),
            )


if __name__ == "__main__":
    print("\nHYTOMA V2 REAL POSTGRESQL QUEUE TEST\n")

    url = verified_test_url()

    def local_connect():
        return psycopg.connect(
            url,
            row_factory=dict_row,
            connect_timeout=5,
        )

    # This patch redirects every db.py connection,
    # including the advisory-lock connection,
    # to our isolated local Docker PostgreSQL.
    with patch.object(
        db,
        "db_connect",
        side_effect=local_connect,
    ):
        try:
            setup_test_data(local_connect)

            test_queue_ordering(local_connect)
            test_stale_recovery(local_connect)

            print(
                "\nSUCCESS: PostgreSQL queue tests passed"
            )
        finally:
            cleanup(local_connect)
