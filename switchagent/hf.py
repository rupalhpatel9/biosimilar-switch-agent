"""Hugging Face access. Every model download goes through token(), which reads HF_TOKEN from .env.

The token is passed explicitly to every from_pretrained / SentenceTransformer call and is also left in the process
environment (huggingface_hub reads HF_TOKEN), so any other Hub call made by the libraries uses it too.
Never printed or logged. Without a token, downloads still work for public models, just with lower rate limits.
"""
import os

from . import db


def token():
    db.load_env()                      # .env -> os.environ (existing environment variables win); never prints values
    return os.environ.get('HF_TOKEN') or None


def status() -> str:
    """'set' or 'not set': for reports. Never returns the token itself."""
    return 'set' if token() else 'not set'
