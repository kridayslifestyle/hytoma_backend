
"""Verify HYTOMA image/video template payloads.

Uses mocked requests. No real Meta submissions.
"""

import unittest
from unittest.mock import Mock, patch

from marketing.create_template import create_marketing_template


class MarketingTemplatePayloadTests(unittest.TestCase):

    @patch("marketing.create_template.requests.post")
    def test_image_header_payload(self, mock_post):
        response = Mock()
        response.json.return_value = {
            "id": "test_template_id",
            "status": "PENDING",
        }
        mock_post.return_value = response

        create_marketing_template(
            name="hytoma_test_image",
            body="Explore HYTOMA smart home solutions.",
            category="MARKETING",
            media_type="IMAGE",
            media_handle="test_media_handle",
        )

        payload = mock_post.call_args.kwargs["json"]

        self.assertEqual(payload["category"], "MARKETING")

        header = payload["components"][0]

        self.assertEqual(header["type"], "HEADER")
        self.assertEqual(header["format"], "IMAGE")
        self.assertEqual(
            header["example"]["header_handle"],
            ["test_media_handle"],
        )

        self.assertEqual(
            payload["components"][1]["type"],
            "BODY",
        )

    @patch("marketing.create_template.requests.post")
    def test_video_header_payload(self, mock_post):
        response = Mock()
        response.json.return_value = {
            "id": "test_template_id",
            "status": "PENDING",
        }
        mock_post.return_value = response

        create_marketing_template(
            name="hytoma_test_video",
            body="HYTOMA automation solutions.",
            category="UTILITY",
            media_type="VIDEO",
            media_handle="test_video_handle",
        )

        payload = mock_post.call_args.kwargs["json"]

        self.assertEqual(
            payload["components"][0]["format"],
            "VIDEO",
        )

    @patch("marketing.create_template.requests.post")
    def test_authentication_rejects_media(self, mock_post):
        with self.assertRaises(ValueError):
            create_marketing_template(
                name="hytoma_test_auth",
                category="AUTHENTICATION",
                media_type="IMAGE",
                media_handle="test_handle",
            )

        mock_post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
