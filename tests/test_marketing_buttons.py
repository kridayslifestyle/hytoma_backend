
"""HYTOMA — Tests for WhatsApp template buttons and footers."""

import unittest
from unittest.mock import Mock, patch

from marketing.create_template import (
    create_marketing_template,
    validate_template_buttons,
)


class MarketingButtonTests(unittest.TestCase):

    def test_phone_button(self):
        buttons = validate_template_buttons([
            {
                "type": "PHONE_NUMBER",
                "text": "Get Offer Details",
                "phone_number": "+919876543210",
            }
        ])

        self.assertEqual(
            buttons[0]["type"],
            "PHONE_NUMBER",
        )
        self.assertEqual(
            buttons[0]["phone_number"],
            "+919876543210",
        )

    def test_website_button(self):
        buttons = validate_template_buttons([
            {
                "type": "URL",
                "text": "Visit Website",
                "url": "https://example.com",
            }
        ])

        self.assertEqual(
            buttons[0]["type"],
            "URL",
        )

    def test_quick_reply_buttons(self):
        buttons = validate_template_buttons([
            {
                "type": "QUICK_REPLY",
                "text": "I'm Interested",
            },
            {
                "type": "QUICK_REPLY",
                "text": "More Details",
            },
        ])

        self.assertEqual(len(buttons), 2)

    def test_invalid_phone_rejected(self):
        with self.assertRaises(ValueError):
            validate_template_buttons([
                {
                    "type": "PHONE_NUMBER",
                    "text": "Call Now",
                    "phone_number": "9876543210",
                }
            ])

    def test_duplicate_labels_rejected(self):
        with self.assertRaises(ValueError):
            validate_template_buttons([
                {
                    "type": "QUICK_REPLY",
                    "text": "Interested",
                },
                {
                    "type": "QUICK_REPLY",
                    "text": "interested",
                },
            ])

    @patch.dict(
        "os.environ",
        {
            "WHATSAPP_ACCESS_TOKEN": "test_token",
            "WHATSAPP_BUSINESS_ACCOUNT_ID": "123456",
        },
    )
    @patch("marketing.create_template.requests.post")
    def test_footer_and_phone_payload(self, mock_post):

        response = Mock()
        response.json.return_value = {
            "id": "test_template",
            "status": "PENDING",
        }
        mock_post.return_value = response

        create_marketing_template(
            name="hytoma_button_test",
            body="Discover HYTOMA home automation.",
            category="MARKETING",
            footer="HYTOMA Automation LLP",
            buttons=[
                {
                    "type": "PHONE_NUMBER",
                    "text": "Get Offer Details",
                    "phone_number": "+919876543210",
                }
            ],
        )

        payload = mock_post.call_args.kwargs["json"]
        components = payload["components"]

        self.assertEqual(
            [item["type"] for item in components],
            ["BODY", "FOOTER", "BUTTONS"],
        )

        self.assertEqual(
            components[1]["text"],
            "HYTOMA Automation LLP",
        )

        self.assertEqual(
            components[2]["buttons"][0]["type"],
            "PHONE_NUMBER",
        )

    @patch("marketing.create_template.requests.post")
    def test_authentication_custom_buttons_rejected(
        self,
        mock_post,
    ):
        with self.assertRaises(ValueError):
            create_marketing_template(
                name="hytoma_otp_test",
                category="AUTHENTICATION",
                buttons=[
                    {
                        "type": "QUICK_REPLY",
                        "text": "Interested",
                    }
                ],
            )

        mock_post.assert_not_called()

    
    def test_marketing_api_accepts_footer_and_buttons(self):
        from marketing.api import CreateTemplateRequest

        template = CreateTemplateRequest(
            name="hytoma_footer_button_test",
            category="MARKETING",
            language="en_US",
            body="Discover HYTOMA smart home automation.",
            footer="HYTOMA AUTOMATION LLP",
            buttons=[
                {
                    "type": "PHONE_NUMBER",
                    "text": "Call Now",
                    "phone_number": "+917093419456",
                },
                {
                    "type": "URL",
                    "text": "Visit Us",
                    "url": "https://hytoma.com",
                },
            ],
            media_type="IMAGE",
            media_handle="test_media_handle",
        )

        self.assertEqual(template.category, "MARKETING")
        self.assertEqual(template.footer, "HYTOMA AUTOMATION LLP")
        self.assertEqual(len(template.buttons), 2)



if __name__ == "__main__":
    unittest.main()
