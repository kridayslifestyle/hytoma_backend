
"""HYTOMA Marketing Media API Tests.

Uses generated test images and mocked Meta requests.
Does not connect to Railway or send WhatsApp messages.
"""

import unittest
from io import BytesIO
from unittest.mock import patch

from PIL import Image
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pathlib import Path
from auth import require_admin
from marketing.api import router
from marketing.upload_limit import (
    MediaUploadSizeLimitMiddleware,
    MAX_UPLOAD_REQUEST_BYTES,
)

def make_image(image_format="JPEG"):
    buffer = BytesIO()

    Image.new(
        "RGB",
        (100, 100),
        "white",
    ).save(buffer, format=image_format)

    return buffer.getvalue()


class MarketingMediaAPITests(unittest.TestCase):

    def setUp(self):
        self.app = FastAPI()
        self.app.include_router(router)
        self.url = "/admin/marketing/media/upload"
        self.app.add_middleware(MediaUploadSizeLimitMiddleware)

    def authenticate_test_admin(self):
        # Override applies only to this isolated test app.
        self.app.dependency_overrides[require_admin] = (
            lambda: True
        )

    def test_unauthenticated_request(self):
        client = TestClient(self.app)

        response = client.post(
            self.url,
            files={
                "file": (
                    "poster.jpg",
                    make_image(),
                    "image/jpeg",
                ),
            },
        )

        self.assertEqual(response.status_code, 401)

    def test_valid_jpeg_upload(self):
        self.authenticate_test_admin()
        client = TestClient(self.app)

        with (
            patch(
                "marketing.api.create_upload_session",
                return_value="test_session",
            ) as session_mock,
            patch(
                "marketing.api.upload_template_media",
                return_value="test_handle",
            ) as upload_mock,
        ):
            response = client.post(
                self.url,
                files={
                    "file": (
                        "poster.jpg",
                        make_image("JPEG"),
                        "image/jpeg",
                    ),
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()["media_handle"],
            "test_handle",
        )

        session_mock.assert_called_once()
        upload_mock.assert_called_once()

    def test_valid_png_upload(self):
        self.authenticate_test_admin()
        client = TestClient(self.app)

        with (
            patch(
                "marketing.api.create_upload_session",
                return_value="test_session",
            ),
            patch(
                "marketing.api.upload_template_media",
                return_value="test_handle",
            ),
        ):
            response = client.post(
                self.url,
                files={
                    "file": (
                        "poster.png",
                        make_image("PNG"),
                        "image/png",
                    ),
                },
            )

        self.assertEqual(response.status_code, 200)

    def test_fake_jpeg_rejected(self):
        self.authenticate_test_admin()
        client = TestClient(self.app)

        with patch(
            "marketing.api.create_upload_session"
        ) as session_mock:
            response = client.post(
                self.url,
                files={
                    "file": (
                        "fake.jpg",
                        b"\xff\xd8\xffFAKE\xff\xd9",
                        "image/jpeg",
                    ),
                },
            )

        self.assertEqual(response.status_code, 422)
        session_mock.assert_not_called()

    def test_oversized_upload(self):
        self.authenticate_test_admin()
        client = TestClient(self.app)

        oversized_data = b"A" * (
            5 * 1024 * 1024 + 1
        )

        with patch(
            "marketing.api.create_upload_session"
        ) as session_mock:
            response = client.post(
                self.url,
                files={
                    "file": (
                        "large.jpg",
                        oversized_data,
                        "image/jpeg",
                    ),
                },
            )

        self.assertEqual(response.status_code, 413)
        session_mock.assert_not_called()

    
    def test_valid_mp4_upload(self):
        """Validate a real MP4 and mock the Meta upload."""

        self.authenticate_test_admin()
        client = TestClient(self.app)

        video_path = (
            Path(__file__).resolve().parent
            / "sample_video.mp4"
        )

        video_data = video_path.read_bytes()

        with (
            patch(
                "marketing.api.create_upload_session",
                return_value="test_video_session",
            ) as session_mock,
            patch(
                "marketing.api.upload_template_media",
                return_value="test_video_handle",
            ) as upload_mock,
        ):
            response = client.post(
                self.url,
                files={
                    "file": (
                        "sample_video.mp4",
                        video_data,
                        "video/mp4",
                    ),
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()["media_handle"],
            "test_video_handle",
        )

        session_mock.assert_called_once()
        upload_mock.assert_called_once()

    def test_invalid_mp4_rejected(self):
        """Reject fake MP4 data without contacting Meta."""

        self.authenticate_test_admin()
        client = TestClient(self.app)

        with patch(
            "marketing.api.create_upload_session"
        ) as session_mock:
            response = client.post(
                self.url,
                files={
                    "file": (
                        "fake.mp4",
                        b"\x00\x00\x00\x18ftypisomFAKE",
                        "video/mp4",
                    ),
                },
            )

        self.assertEqual(response.status_code, 422)
        session_mock.assert_not_called()


    
    def test_request_above_total_limit(self):
        """Reject oversized requests before file processing."""

        self.authenticate_test_admin()
        client = TestClient(self.app)

        with patch(
            "marketing.api.create_upload_session"
        ) as session_mock:

            response = client.post(
                self.url,
                files={
                    "file": (
                        "oversized.mp4",
                        b"A" * MAX_UPLOAD_REQUEST_BYTES,
                        "video/mp4",
                    ),
                },
            )

        self.assertEqual(response.status_code, 413)
        session_mock.assert_not_called()

    def test_declared_oversized_request(self):
        """Reject a request with an excessive Content-Length."""

        self.authenticate_test_admin()
        client = TestClient(self.app)

        with patch(
            "marketing.api.create_upload_session"
        ) as session_mock:

            response = client.post(
                self.url,
                content=b"",
                headers={
                    "Content-Length": str(
                        MAX_UPLOAD_REQUEST_BYTES + 1
                    ),
                    "Content-Type": "application/octet-stream",
                },
            )

        self.assertEqual(response.status_code, 413)
        session_mock.assert_not_called()

    
    def test_oversized_upload_without_content_length(self):
        """
        Ensure streamed uploads without Content-Length
        are rejected before reaching the API endpoint.
        """

        self.authenticate_test_admin()

        client = TestClient(self.app)

        def generate_body():
            yield b"A" * (MAX_UPLOAD_REQUEST_BYTES // 2)
            yield b"B" * (MAX_UPLOAD_REQUEST_BYTES // 2 + 1)

        with patch(
            "marketing.api.create_upload_session"
        ) as session_mock:

            response = client.post(
                self.url,
                content=generate_body(),
                headers={
                    "Content-Type": "application/octet-stream",
                },
            )

        self.assertEqual(response.status_code, 413)
        session_mock.assert_not_called()



if __name__ == "__main__":
    unittest.main()
