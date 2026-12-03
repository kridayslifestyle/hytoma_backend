
"""HYTOMA V2 queue tests — no real DB or Meta calls."""

from contextlib import contextmanager, nullcontext
from unittest.mock import patch

import db
from qualification import decide_next


class FakeDatabase:
    def __init__(self, response, paused=False):
        self.job = {
            "inbound_message_id": "test_inbound_001",
            "phone": "919999999999",
            "response_payload": response,
            "status": "pending",
        }
        self.paused = paused
        self.saved_messages = []
        self.queries = []

    @contextmanager
    def connect(self):
        yield FakeConnection(self)


class FakeConnection:
    def __init__(self, database):
        self.database = database

    def cursor(self):
        return FakeCursor(self.database)


class FakeCursor:
    def __init__(self, database):
        self.database = database
        self.result = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, query, params=None):
        sql = " ".join(query.lower().split())
        self.database.queries.append(sql)

        job = self.database.job

        
        if (
            "from bot_outbound_requests" in sql
            and "for update" in sql
            and "limit 1" in sql
        ):
            self.result = (
                dict(job)
                if job["status"] == "pending"
                else None
            )


        elif "select bot_paused" in sql:
            self.result = {
                "bot_paused": self.database.paused
            }

        
        elif "update bot_outbound_requests" in sql:
            # Inspect only the SET clause, not the WHERE clause.
            set_clause = sql.split(" set ", 1)[1].split(
                " where ", 1
            )[0]

            if "status = 'accepted'" in set_clause:
                job["status"] = "accepted"
                job["whatsapp_message_id"] = params[0]

            elif "status = 'cancelled'" in set_clause:
                job["status"] = "cancelled"

            elif "status = 'sending'" in set_clause:
                job["status"] = "sending"


        elif "insert into chat_messages" in sql:
            self.database.saved_messages.append({
                "phone": params[0],
                "message_id": params[1],
                "type": params[2],
                "body": params[3],
            })

    def fetchone(self):
        return self.result


def opening_response():
    lead, response = decide_next(None, "Hi")
    assert response["type"] == "sequence"
    return response


def run_worker(fake_db, sender, unknown_handler):
    with (
        patch.object(
            db, "db_connect",
            side_effect=fake_db.connect
        ),
        patch.object(
            db, "customer_send_guard",
            side_effect=lambda phone: nullcontext()
        ),
        patch.object(
            db, "send_qualification_reply",
            side_effect=sender
        ),
        patch.object(
            db, "mark_bot_outbound_unknown",
            side_effect=unknown_handler
        ),
    ):
        return db.process_next_bot_outbound()


def test_success():
    fake_db = FakeDatabase(opening_response())
    calls = []

    def fake_sender(phone, response):
        calls.append(response)

        return {
            "messages": [
                {"id": f"fake_meta_{len(calls)}"}
            ]
        }

    def unexpected_unknown(*args):
        raise AssertionError(
            "Successful job should not become unknown"
        )

    result = run_worker(
        fake_db, fake_sender, unexpected_unknown
    )

    assert result is True
    assert len(calls) == 2
    assert calls[0]["type"] == "text"
    assert calls[1]["type"] == "list"

    assert len(fake_db.saved_messages) == 2
    assert fake_db.saved_messages[0]["message_id"] == "fake_meta_1"
    assert fake_db.saved_messages[1]["message_id"] == "fake_meta_2"
    assert fake_db.job["status"] == "accepted"

    print("PASS: Both outgoing messages accepted")
    print("PASS: Messages persisted in order")


def test_second_send_failure():
    fake_db = FakeDatabase(opening_response())
    calls = []
    unknown_calls = []

    def fake_sender(phone, response):
        calls.append(response)

        if len(calls) == 2:
            raise RuntimeError("Simulated Meta failure")

        return {
            "messages": [{"id": "fake_meta_1"}]
        }

    def fake_unknown(inbound_id, reason):
        unknown_calls.append((inbound_id, str(reason)))
        fake_db.job["status"] = "unknown"

    result = run_worker(
        fake_db, fake_sender, fake_unknown
    )

    assert result is True
    assert len(calls) == 2
    assert len(fake_db.saved_messages) == 1
    assert fake_db.saved_messages[0]["message_id"] == "fake_meta_1"
    assert fake_db.job["status"] == "unknown"
    assert len(unknown_calls) == 1

    # An unknown job must not be selected again.
    def should_not_send(*args):
        raise AssertionError("Unknown job retried!")

    result = run_worker(
        fake_db, should_not_send, fake_unknown
    )

    assert result is False

    print("PASS: First message preserved after failure")
    print("PASS: Failed sequence marked unknown")
    print("PASS: Unknown job not automatically retried")


def test_admin_pause():
    fake_db = FakeDatabase(
        opening_response(),
        paused=True
    )

    def should_not_send(*args):
        raise AssertionError(
            "Bot sent message while paused!"
        )

    def unexpected_unknown(*args):
        raise AssertionError(
            "Paused job should not become unknown"
        )

    result = run_worker(
        fake_db, should_not_send, unexpected_unknown
    )

    assert result is True
    assert fake_db.job["status"] == "cancelled"
    assert not fake_db.saved_messages

    print("PASS: Admin pause cancels bot messages")


if __name__ == "__main__":
    print("\nHYTOMA V2 ISOLATED QUEUE TEST\n")

    test_success()
    test_second_send_failure()
    test_admin_pause()

    print("\nSUCCESS: All isolated queue tests passed")
