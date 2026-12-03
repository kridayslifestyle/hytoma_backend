
"""HYTOMA V2 WhatsApp sender tests.

No real WhatsApp messages are sent.
The Meta API sender is replaced by a mock.
"""

from unittest.mock import patch

from qualification import decide_next
from whatsapp_service import send_qualification_reply


def run_test():

    lead, response = decide_next(None, "Hi HYTOMA")

    assert response["type"] == "sequence"
    assert len(response["messages"]) == 2

    captured_payloads = []

    def fake_meta_sender(payload):
        captured_payloads.append(payload)

        return {
            "messaging_product": "whatsapp",
            "messages": [
                {
                    "id": (
                        f"test_message_"
                        f"{len(captured_payloads)}"
                    )
                }
            ]
        }

    with patch(
        "whatsapp_service.send_whatsapp_payload",
        side_effect=fake_meta_sender,
    ):

        # Simulate the queue sending each message.
        for message in response["messages"]:
            result = send_qualification_reply(
                "919999999999",
                message,
            )

            assert result["messages"][0]["id"]

    assert len(captured_payloads) == 2

    # First outgoing message must be welcome text.
    first = captured_payloads[0]

    assert first["type"] == "text"
    assert (
        "Welcome to HYTOMA Automation!"
        in first["text"]["body"]
    )

    # Second outgoing message must be
    # the interactive project-type list.
    second = captured_payloads[1]

    assert second["type"] == "interactive"

    interactive = second["interactive"]

    assert interactive["type"] == "list"

    rows = interactive["action"]["sections"][0]["rows"]

    assert len(rows) == 4

    expected_titles = [
        "2BHK",
        "3BHK",
        "Villa",
        "Apartment",
    ]

    actual_titles = [
        row["title"]
        for row in rows
    ]

    assert actual_titles == expected_titles

    # Test special message for Full Automation.
    lead, _ = decide_next(
        lead,
        "project_3bhk",
    )

    lead, response = decide_next(
        lead,
        "automation_full",
    )

    assert response["type"] == "sequence"
    assert len(response["messages"]) == 2

    captured_payloads.clear()

    with patch(
        "whatsapp_service.send_whatsapp_payload",
        side_effect=fake_meta_sender,
    ):

        for message in response["messages"]:
            send_qualification_reply(
                "919999999999",
                message,
            )

    assert len(captured_payloads) == 2

    assert captured_payloads[0]["type"] == "text"
    assert (
        "Great choice!"
        in captured_payloads[0]["text"]["body"]
    )

    assert captured_payloads[1]["type"] == "interactive"

    print("PASS: Welcome message payload")
    print("PASS: Project type interactive list")
    print("PASS: Four project options")
    print("PASS: Correct message ordering")
    print("PASS: Full Automation appreciation message")
    print("PASS: Project status interactive list")
    print("PASS: No real Meta API requests")

    print("\nSUCCESS: WhatsApp sender payload tests passed")


if __name__ == "__main__":
    run_test()
