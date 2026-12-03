
"""HYTOMA — Manual Meta media upload verification.

Run from the backend project root.

Creates a small test image and uploads it to Meta.
Does not create templates or send WhatsApp messages.
"""

from io import BytesIO

from PIL import Image

from marketing.media_upload import (
    validate_media_content,
    create_upload_session,
    upload_template_media,
)


def main():
    # Generate a valid small JPEG in memory.
    buffer = BytesIO()

    Image.new(
        "RGB",
        (300, 200),
        "white",
    ).save(buffer, format="JPEG")

    file_data = buffer.getvalue()

    filename = "hytoma_upload_test.jpg"
    mime_type = "image/jpeg"

    # Validate the image locally.
    validate_media_content(
        filename=filename,
        mime_type=mime_type,
        file_data=file_data,
    )

    print("Image validation: PASSED")

    # Step 1: Create a real Meta upload session.
    session_id = create_upload_session(
        file_size=len(file_data),
        mime_type=mime_type,
        filename=filename,
    )

    print("Meta upload session: CREATED")

    # Step 2: Upload the image bytes.
    media_handle = upload_template_media(
        session_id=session_id,
        file_data=file_data,
    )

    if not media_handle:
        raise RuntimeError(
            "Meta returned an empty media handle"
        )

    # Avoid printing the complete handle.
    print("Meta image upload: SUCCESS")
    print("Media handle received:", True)
    print("Media handle length:", len(media_handle))


if __name__ == "__main__":
    main()
