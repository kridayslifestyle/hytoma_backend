
"""HYTOMA V2 concurrent-worker test.

Uses isolated Docker PostgreSQL.
Meta WhatsApp sending is fully mocked.
"""

from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock
from unittest.mock import patch

import psycopg
from psycopg.rows import dict_row

import db

from test_postgres_v2 import verified_test_url

from test_postgres_queue_v2 import (
    setup_test_data,
    add_job,
    get_job_status,
    cleanup,
    EVENT_A,
    EVENT_B,
)


def run_test():
    url = verified_test_url()

    def local_connect():
        return psycopg.connect(
            url,
            row_factory=dict_row,
            connect_timeout=5,
        )

    first_send_started = Event()
    release_first_send = Event()
    calls_lock = Lock()
    sent_messages = []

    def fake_sender(phone, response):
        body = response["body"]

        with calls_lock:
            sent_messages.append(body)
            position = len(sent_messages)

        if EVENT_A in body:
            first_send_started.set()

            if not release_first_send.wait(timeout=15):
                raise RuntimeError(
                    "Timed out waiting to release first send"
                )

        return {
            "messages": [
                {"id": f"fake_concurrent_{position}"}
            ]
        }

    with (
        patch.object(
            db,
            "db_connect",
            side_effect=local_connect,
        ),
        patch.object(
            db,
            "send_qualification_reply",
            side_effect=fake_sender,
        ),
    ):
        setup_test_data(local_connect)

        try:
            # First message is older.
            add_job(
                local_connect,
                EVENT_A,
                "pending",
                4,
            )

            # Second message belongs to same customer.
            add_job(
                local_connect,
                EVENT_B,
                "pending",
                3,
            )

            with ThreadPoolExecutor(max_workers=2) as pool:
                first_worker = pool.submit(
                    db.process_next_bot_outbound
                )

                try:
                    assert first_send_started.wait(timeout=10), (
                        "First worker did not begin sending"
                    )

                    assert get_job_status(
                        local_connect, EVENT_A
                    ) == "sending"

                    print(
                        "PASS: First worker reserved "
                        "the earlier message"
                    )

                    # First worker is still processing.
                    # Second worker must not overtake it.
                    second_worker = pool.submit(
                        db.process_next_bot_outbound
                    )

                    second_result = second_worker.result(
                        timeout=10
                    )

                    assert second_result is False

                    assert get_job_status(
                        local_connect, EVENT_B
                    ) == "pending"

                    assert len(sent_messages) == 1

                    print(
                        "PASS: Second worker cannot "
                        "overtake first worker"
                    )

                finally:
                    release_first_send.set()

                assert first_worker.result(timeout=10) is True

            assert get_job_status(
                local_connect, EVENT_A
            ) == "accepted"

            print(
                "PASS: First message completed successfully"
            )

            # The second job should now be eligible.
            result = db.process_next_bot_outbound()

            assert result is True

            assert get_job_status(
                local_connect, EVENT_B
            ) == "accepted"

            assert len(sent_messages) == 2

            assert EVENT_A in sent_messages[0]
            assert EVENT_B in sent_messages[1]

            print(
                "PASS: Second message processed "
                "after first"
            )

            print(
                "PASS: Both messages accepted in order"
            )

            print(
                "\nSUCCESS: Concurrent-worker test passed"
            )

        finally:
            release_first_send.set()
            cleanup(local_connect)


if __name__ == "__main__":
    print("\nHYTOMA V2 CONCURRENCY TEST\n")
    run_test()
