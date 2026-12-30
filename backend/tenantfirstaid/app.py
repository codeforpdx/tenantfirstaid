"""Flask application entry point: builds the app, CORS, rate limiting, mail, and routes.

Registers :class:`~tenantfirstaid.chat.ChatView` at ``/api/query`` and the feedback
route at ``/api/feedback``. Run locally with ``mise run serve``.
"""

import logging
import os
from typing import Tuple

from flask import Flask
from flask_cors import CORS
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_mailman import Mail

from .app_env import AppEnv
from .chat import ChatView
from .feedback import send_feedback
from .google_auth import load_env_file
from .logger import configure_logging

# Take the .env snapshot explicitly rather than inheriting it from whatever .chat
# happens to import. The reads below (ENV, the MAIL_* settings) need it, and the
# load is cached, so this is the same one-time snapshot every other reader gets.
load_env_file()

# Configure logging after the load so ENV from .env is honored.
configure_logging()

app_env = AppEnv.from_env(load_env_file())
# Logged so that a server which has lost ENV, and so counts as dev, is noticed.
logging.getLogger(__name__).info("ENV=%s", app_env)

app = Flask(__name__)

limiter = Limiter(
    get_remote_address,
    app=app,
    storage_uri="memory://",
)
"""Rate limiter middleware for the Flask app."""

ALLOWED_ORIGINS = [
    "https://tenantfirstaid.com",
    "https://www.tenantfirstaid.com",
]
"""CORS allowed origins for production. Expanded with localhost during development."""

if app_env is AppEnv.DEV:
    ALLOWED_ORIGINS.extend(
        [
            "http://localhost:3000",
            "http://127.0.0.1:3000",
            "http://localhost:5173",  # Vite default
            "http://127.0.0.1:5173",
        ]
    )

CORS(app, origins=ALLOWED_ORIGINS, supports_credentials=True)

app.config["MAIL_SERVER"] = os.getenv("MAIL_SERVER")
app.config["MAIL_PORT"] = os.getenv("MAIL_PORT")
app.config["MAIL_USE_TLS"] = True
app.config["MAIL_USERNAME"] = os.getenv("SENDER_EMAIL")
app.config["MAIL_PASSWORD"] = os.getenv("APP_PASSWORD")
app.config["MAIL_DEFAULT_SENDER"] = os.getenv("SENDER_EMAIL")

mail = Mail(app)
"""Flask-Mail extension for sending user feedback emails."""


# Rate limit the costly /api/query endpoint: each call fans out to Vertex AI RAG
# plus a Gemini completion, so unthrottled traffic is a direct cost and
# availability risk. The budget is tunable without a redeploy via QUERY_RATE_LIMIT
# and defaults to a value that allows a normal back-and-forth chat but blocks
# scripted abuse.
QUERY_RATE_LIMIT = os.getenv("QUERY_RATE_LIMIT", "10 per minute")
chat_view = limiter.limit(QUERY_RATE_LIMIT)(ChatView.as_view("chat"))
app.add_url_rule("/api/query", view_func=chat_view, methods=["POST"])


@limiter.limit("3 per minute")
def feedback_route() -> Tuple[str, int]:
    """Handle POST /api/feedback requests with rate limiting.

    Delegates to send_feedback() for processing. Rate limited to 3 requests per
    minute to prevent abuse.

    Returns:
        Tuple of (status_message, HTTP_status_code) from send_feedback().
    """
    return send_feedback()


app.add_url_rule(
    "/api/feedback",
    endpoint="feedback",
    view_func=feedback_route,
    methods=["POST"],
)

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5001)
