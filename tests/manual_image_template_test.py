
"""HYTOMA — One-time image template submission test.

Creates a sample JPEG, uploads it to Meta,
then submits one Marketing template for review.

Does not send any WhatsApp messages.
"""

from io import BytesIO
from uuid import uuid4

from PIL import Image, ImageDraw

from marketing.media_upload import (
    validate_media_content,
    create_upload_session,
    upload_template_media,
)
from marketing.create_template import create_marketing_template


def main():
    filename = "hytoma_image_template_test.jpg"
    mime_type = "image/jpeg"

    # Create a simple branded test image.
    image = Image.new("RGB", (800, 450), "#eaf3ff")
    draw = ImageDraw.Draw(image)

    draw.text(
        (240, 190),
        "HYTOMA AUTOMATION",
        fill="#12356b",
    )

    buffer = BytesIO()
    image.save(buffer, format="JPEG", quality=90)
    file_data = buffer.getvalue()

    validate_media_content(
        filename=filename,
        mime_type=mime_type,
        file_data=file_data,
    )

    print("Image validation: PASSED")

    # One real image upload to Meta.
    session_id = create_upload_session(
        file_size=len(file_data),
        mime_type=mime_type,
        filename=filename,
    )

    media_handle = upload_template_media(
        session_id=session_id,
        file_data=file_data,
    )

    if not media_handle:
        raise RuntimeError("Meta did not return a media handle")

    print("Image upload: SUCCESS")

    # Unique name prevents accidental name collisions.
    template_name = (
        "hytoma_image_test_" + uuid4().hex[:8]
    )

    print("Template name:", template_name)

    confirmation = input(
        "Submit one real Marketing template to Meta? "
        "Type YES: "
    )

    if confirmation != "YES":
        print("Template submission cancelled.")
        return

    result = create_marketing_template(
        name=template_name,
        category="MARKETING",
        language="en_US",
        body=(
            "Discover smart home automation solutions "
            "from HYTOMA Automation. "
            "Reply if you would like more information."
        ),
        media_type="IMAGE",
        media_handle=media_handle,
    )

    print("Template submission accepted by Meta")
    print("Template ID returned:", bool(result.get("id")))
    print("Initial status:", result.get("status", "Not provided"))
    print("Template name:", template_name)


if __name__ == "__main__":
    main()
