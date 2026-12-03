
"""Safety checks for HYTOMA integration tests."""

import os
from urllib.parse import urlparse
from dotenv import load_dotenv

load_dotenv()


def require_test_database():
    test_url = os.getenv("TEST_DATABASE_URL", "").strip()
    production_url = os.getenv("DATABASE_URL", "").strip()

    if not test_url:
        raise RuntimeError(
            "TEST_DATABASE_URL is not configured. "
            "Database integration tests are blocked."
        )

    if test_url == production_url:
        raise RuntimeError(
            "TEST_DATABASE_URL matches DATABASE_URL. "
            "Refusing to use the production database."
        )

    hostname = urlparse(test_url).hostname or ""

    if not hostname:
        raise RuntimeError(
            "Invalid TEST_DATABASE_URL."
        )

    if hostname.endswith(".railway.internal"):
        raise RuntimeError(
            "Railway internal database detected. "
            "Use a separately verified test database."
        )

    return test_url


if __name__ == "__main__":
    try:
        require_test_database()
        print("TEST DATABASE SAFETY CHECK PASSED")
    except RuntimeError as exc:
        print(f"TEST DATABASE BLOCKED: {exc}")
