
"""
HYTOMA bot/admin concurrency integration test.

REQUIREMENTS:
- Dedicated staging PostgreSQL database
- No active bot worker connected to that database
- HYTOMA_CONCURRENCY_TEST=STAGING_ONLY
- DATABASE_URL points to staging, never production

The WhatsApp sender is mocked.
No requests are made to Meta.
"""

import os
import secrets
import threading
import time
import uuid
import requests

from contextlib import contextmanager
from unittest.mock import patch

from psycopg.types.json import Jsonb

import db
import admin_api
import whatsapp_service

if os.getenv("HYTOMA_CONCURRENCY_TEST") != "STAGING_ONLY":
    raise SystemExit(
        "TEST BLOCKED: Set "
        "HYTOMA_CONCURRENCY_TEST=STAGING_ONLY "
        "only with an isolated staging database."
    )

if not os.getenv("DATABASE_URL"):
    raise SystemExit(
        "TEST BLOCKED: DATABASE_URL is missing."
    )


def new_phone():
    # Fictional identifier used only in the test DB.
    return "99" + str(
        secrets.randbelow(10**10)
    ).zfill(10)


def new_job_id():
    return "concurrency-" + str(uuid.uuid4())



def seed_job(phone, job_id):
    response = {
        "type": "text",
        "body": "HYTOMA concurrency test reply",
    }

    with db.db_connect() as conn:
        with conn.cursor() as cur:

            # 1. Create the temporary test lead.
            cur.execute(
                """
                INSERT INTO leads (
                    phone,
                    step,
                    status,
                    bot_paused
                )
                VALUES (
                    %s,
                    'status',
                    'screening',
                    FALSE
                )
                """,
                (phone,),
            )

            # 2. Create the corresponding inbound event.
            # The outbound job references this message ID.
            cur.execute(
                """
                INSERT INTO inbound_events (
                    message_id,
                    phone,
                    message_text,
                    state
                )
                VALUES (
                    %s,
                    %s,
                    'HYTOMA concurrency test input',
                    'processed'
                )
                """,
                (
                    job_id,
                    phone,
                ),
            )

            # 3. Create the pending automated reply.
            cur.execute(
                """
                INSERT INTO bot_outbound_requests (
                    inbound_message_id,
                    phone,
                    response_payload,
                    status
                )
                VALUES (
                    %s,
                    %s,
                    %s,
                    'pending'
                )
                """,
                (
                    job_id,
                    phone,
                    Jsonb(response),
                ),
            )



def get_state(phone, job_id):
    with db.db_connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT bot_paused
                FROM leads
                WHERE phone = %s
                """,
                (phone,),
            )
            lead = cur.fetchone()

            cur.execute(
                """
                SELECT status, whatsapp_message_id
                FROM bot_outbound_requests
                WHERE inbound_message_id = %s
                """,
                (job_id,),
            )
            job = cur.fetchone()

    return lead, job



def cleanup(phone, job_id, fake_message_id):
    with db.db_connect() as conn:
        with conn.cursor() as cur:

            # Delete the mocked outgoing chat message.
            cur.execute(
                """
                DELETE FROM chat_messages
                WHERE whatsapp_message_id = %s
                """,
                (fake_message_id,),
            )

            # Delete the outbound job first because
            # it references the inbound event.
            cur.execute(
                """
                DELETE FROM bot_outbound_requests
                WHERE inbound_message_id = %s
                """,
                (job_id,),
            )

            # Delete the test inbound event.
            cur.execute(
                """
                DELETE FROM inbound_events
                WHERE message_id = %s
                """,
                (job_id,),
            )

            # Finally delete the temporary lead.
            cur.execute(
                """
                DELETE FROM leads
                WHERE phone = %s
                """,
                (phone,),
            )



def start_thread(name, function, errors):
    def runner():
        try:
            function()
        except BaseException as exc:
            errors.append((name, repr(exc)))

    thread = threading.Thread(
        target=runner,
        name=name,
        daemon=True,
    )
    thread.start()
    return thread


def assert_threads_finished(threads, errors):
    for thread in threads:
        thread.join(timeout=10)

    if errors:
        raise AssertionError(
            f"Worker errors: {errors}"
        )

    for thread in threads:
        assert not thread.is_alive(), (
            f"Thread still running: {thread.name}"
        )


def test_bot_first():
    print("\nSCENARIO A: Bot starts first")

    phone = new_phone()
    job_id = new_job_id()
    fake_id = "wamid.MOCK.A." + str(uuid.uuid4())

    sender_entered = threading.Event()
    release_sender = threading.Event()
    admin_started = threading.Event()
    admin_finished = threading.Event()

    errors = []
    send_count = [0]
    threads = []

    def fake_sender(target_phone, response):
        assert target_phone == phone
        send_count[0] += 1
        sender_entered.set()

        if not release_sender.wait(timeout=10):
            raise TimeoutError(
                "Mocked sender release timed out"
            )

        return {
            "messages": [{"id": fake_id}]
        }

    def pause_admin():
        admin_started.set()
        admin_api.control_bot(
            phone,
            admin_api.BotControlRequest(
                paused=True
            ),
        )
        admin_finished.set()

    
    def fake_whatsapp_payload(payload):
        assert payload["to"] == phone
        assert payload["type"] == "text"

        return fake_sender(
            payload["to"],
            {
                "type": "text",
                "body": payload["text"]["body"],
            },
        )


    seed_job(phone, job_id)

    try:
        
        
        with patch.object(
            whatsapp_service,
            "send_whatsapp_payload",
            fake_whatsapp_payload,
        ):


            
            
            assert (
                whatsapp_service.send_whatsapp_payload
                is fake_whatsapp_payload
            ), "WhatsApp payload mock was not installed"

            print("PASS: WhatsApp payload mock installed")



            bot = start_thread(
                "bot-A",
                db.process_next_bot_outbound,
                errors,
            )
            threads.append(bot)

            assert sender_entered.wait(timeout=5), (
                "Bot did not reach mocked sender"
            )

            admin = start_thread(
                "admin-A",
                pause_admin,
                errors,
            )
            threads.append(admin)

            assert admin_started.wait(timeout=5)

            # Admin should be blocked by the
            # bot's customer lock.
            assert not admin_finished.wait(
                timeout=0.5
            ), (
                "Admin pause finished while "
                "the bot still held its lock"
            )

            print(
                "PASS: Admin pause waited "
                "for the bot send"
            )

            release_sender.set()

            assert_threads_finished(
                threads,
                errors,
            )

        lead, job = get_state(
            phone,
            job_id,
        )

        assert send_count[0] == 1
        assert job["status"] == "accepted"
        assert job["whatsapp_message_id"] == fake_id
        assert lead["bot_paused"] is True

        print(
            "PASS: Exactly one mocked send"
        )
        print(
            "PASS: Bot reply accepted "
            "before admin pause completed"
        )
        print(
            "PASS: Final bot state is paused"
        )

    finally:
        release_sender.set()

        for thread in threads:
            thread.join(timeout=10)

        if all(
            not thread.is_alive()
            for thread in threads
        ):
            cleanup(phone, job_id, fake_id)


def test_admin_first():
    print("\nSCENARIO B: Admin pauses first")

    phone = new_phone()
    job_id = new_job_id()
    fake_id = "wamid.MOCK.B." + str(uuid.uuid4())

    bot_reserved = threading.Event()
    allow_bot_lock = threading.Event()

    errors = []
    send_count = [0]
    threads = []

    original_guard = db.customer_send_guard

    @contextmanager
    def delayed_bot_guard(target_phone):
        # Only delay the test bot thread,
        # after it reserves its queue job.
        if (
            threading.current_thread().name
            == "bot-B"
        ):
            bot_reserved.set()

            if not allow_bot_lock.wait(
                timeout=10
            ):
                raise TimeoutError(
                    "Bot lock release timed out"
                )

        with original_guard(target_phone):
            yield

    def fake_sender(target_phone, response):
        send_count[0] += 1

        return {
            "messages": [{"id": fake_id}]
        }

    
    def fake_whatsapp_payload(payload):
        return fake_sender(
            payload["to"],
            {
                "type": "text",
                "body": payload["text"]["body"],
            },
        )


    seed_job(phone, job_id)

    try:
        
        
        with patch.object(
            whatsapp_service,
            "send_whatsapp_payload",
            fake_whatsapp_payload,
        ), patch.object(
            db,
            "customer_send_guard",
            delayed_bot_guard,
        ):
            assert (
                whatsapp_service.send_whatsapp_payload
                is fake_whatsapp_payload
            ), "WhatsApp payload mock was not installed"

            print("PASS: WhatsApp payload mock installed")

            bot = start_thread(
                "bot-B",
                db.process_next_bot_outbound,
                errors,
            )
            threads.append(bot)

            assert bot_reserved.wait(timeout=5), (
                "Bot did not reserve its reply"
            )


            # Admin pauses after reservation,
            # but before bot acquires lock.
            admin_api.control_bot(
                phone,
                admin_api.BotControlRequest(
                    paused=True
                ),
            )

            print(
                "PASS: Admin pause completed "
                "before bot acquired lock"
            )

            allow_bot_lock.set()

            assert_threads_finished(
                threads,
                errors,
            )

        lead, job = get_state(
            phone,
            job_id,
        )

        assert lead["bot_paused"] is True
        assert job["status"] == "cancelled"
        assert send_count[0] == 0

        print(
            "PASS: Reserved bot reply cancelled"
        )
        print(
            "PASS: Meta sender was never called"
        )
        print(
            "PASS: Final bot state is paused"
        )

    finally:
        allow_bot_lock.set()

        for thread in threads:
            thread.join(timeout=10)

        if all(
            not thread.is_alive()
            for thread in threads
        ):
            cleanup(phone, job_id, fake_id)


def main():
    # This test must have exclusive access to
    # the staging outbound queue.
    with db.db_connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT COUNT(*) AS total
                FROM bot_outbound_requests
                WHERE status = 'pending'
                """
            )

            pending = cur.fetchone()["total"]

    assert pending == 0, (
        "Staging queue already has pending jobs. "
        "Use an isolated, idle staging database."
    )

    test_bot_first()
    test_admin_first()

    print(
        "\nSUCCESS: Both HYTOMA "
        "concurrency scenarios passed"
    )


    print(
        "Bot function module:",
        db.process_next_bot_outbound.__module__
    )

    print(
        "Bot uses db module globals:",
        db.process_next_bot_outbound.__globals__
        is db.__dict__
    )

    print(
        "Bot sender reference matches:",
        db.process_next_bot_outbound.__globals__.get(
            "send_qualification_reply"
        ) is db.send_qualification_reply
    )




def block_network_requests(*args, **kwargs):
    raise RuntimeError(
        "SAFETY BLOCK: Network requests are disabled "
        "during HYTOMA concurrency testing. "
        "The WhatsApp sender mock was not applied correctly."
    )


if __name__ == "__main__":

    print("HYTOMA CONCURRENCY TEST")
    print("External HTTP requests: BLOCKED")
    print("WhatsApp Meta API: DISABLED")

    # Prevent all requests-library HTTP calls,
    # including Meta WhatsApp API calls.
    with patch.object(
        requests.sessions.Session,
        "request",
        side_effect=block_network_requests,
    ):
        main()

