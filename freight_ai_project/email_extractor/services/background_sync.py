"""Periodic RFQ-only mailbox synchronization for the FastAPI app lifecycle."""
import asyncio
import logging
import time

from app.config import settings
from app.database import SessionLocal
from email_extractor.services.imap_service import MailboxError, sync_mailbox

logger = logging.getLogger(__name__)


def mailbox_credentials_ready() -> bool:
    if not settings.EMAIL_ADDRESS:
        return False
    if settings.EMAIL_AUTH_METHOD.strip().lower() == "oauth2":
        return bool(settings.EMAIL_OAUTH_ACCESS_TOKEN)
    return bool(settings.EMAIL_APP_PASSWORD)


def sync_configured_folders() -> dict:
    """Sync all configured folders, persisting only classified RFQ emails."""
    folders = [name.strip() for name in settings.EMAIL_SYNC_FOLDERS.split(",") if name.strip()]
    if not folders:
        raise MailboxError("EMAIL_SYNC_FOLDERS does not contain any folders")

    results = []
    with SessionLocal() as db:
        for folder in folders:
            try:
                results.append(sync_mailbox(db, limit=settings.EMAIL_LIMIT, folder=folder))
            except Exception as exc:
                # sync_mailbox rolls back a failed message. Continue to other folders.
                logger.exception("Automatic email sync failed for folder %s", folder)
                results.append({
                    "folder": folder,
                    "error": str(exc),
                    "processed_count": 0,
                    "rfq_count": 0,
                    "skipped_non_rfq_count": 0,
                    "messages": [],
                })

    return {
        "processed_count": sum(item.get("processed_count", 0) for item in results),
        "rfq_count": sum(item.get("rfq_count", 0) for item in results),
        "quote_reply_count": sum(
            1 for item in results for message in item.get("messages", []) if message.get("is_quote_reply")
        ),
        "skipped_non_rfq_count": sum(item.get("skipped_non_rfq_count", 0) for item in results),
        "folders": results,
    }


async def email_sync_loop() -> None:
    """Poll once immediately, then keep a non-overlapping interval between polls."""
    interval = max(1, settings.EMAIL_SYNC_INTERVAL_SECONDS)
    while True:
        started = time.monotonic()
        try:
            summary = await asyncio.to_thread(sync_configured_folders)
            if summary["processed_count"] or summary["skipped_non_rfq_count"]:
                logger.info(
                    "Automatic email sync stored %s RFQ(s), %s customer quote reply/replies; skipped %s non-RFQ message(s)",
                    summary["rfq_count"], summary["quote_reply_count"], summary["skipped_non_rfq_count"],
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Automatic email sync cycle failed")

        delay = max(0, interval - (time.monotonic() - started))
        await asyncio.sleep(delay)
