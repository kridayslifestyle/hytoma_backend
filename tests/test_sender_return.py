
from unittest.mock import patch

from whatsapp_service import send_whatsapp_text

fake_response = {
    "messaging_product": "whatsapp",
    "messages": [{"id": "wamid.TEST123"}]
}

with patch(
    "whatsapp_service.send_whatsapp_payload",
    return_value=fake_response
):
    result = send_whatsapp_text(
        "919999999999",
        "Test message"
    )

assert isinstance(result, dict), (
    f"Expected dict, got {type(result).__name__}"
)

assert (
    result["messages"][0]["id"] == "wamid.TEST123"
)

print("PASS: send_whatsapp_text returns Meta response")
