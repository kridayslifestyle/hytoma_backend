
"""Standalone HYTOMA Marketing API test application."""

from fastapi import FastAPI
from marketing.api import router as marketing_router

app = FastAPI(
    title="HYTOMA Marketing API Test"
)

app.include_router(marketing_router)
