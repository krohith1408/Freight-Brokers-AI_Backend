"""Private customer delivery for shared-truck pickup and drop verification codes."""
import logging

import httpx

from app.config import settings

logger = logging.getLogger(__name__)


def send_stop_otp(phone: str, event: str, otp: str) -> bool:
    """Send a stop code to one customer's phone through the configured Twilio account.

    Code contents are never logged. If SMS is not configured, return False so
    local development remains usable while deployments can provide credentials.
    """
    account = settings.SHARED_TRUCK_SMS_ACCOUNT_SID
    token = settings.SHARED_TRUCK_SMS_AUTH_TOKEN
    sender = settings.SHARED_TRUCK_SMS_FROM
    if not all((account, token, sender)):
        logger.warning("Shared truck SMS delivery is not configured")
        return False
    try:
        response = httpx.post(
            f"https://api.twilio.com/2010-04-01/Accounts/{account}/Messages.json",
            data={"To": phone, "From": sender, "Body": f"Your shared freight {event} verification code is {otp}."},
            auth=(account, token),
            timeout=10.0,
        )
    except httpx.HTTPError:
        logger.error("Shared truck SMS delivery failed for a customer")
        return False
    if response.is_error:
        logger.error("Shared truck SMS delivery failed for a customer")
        return False
    return True


def _send_customer_stop_otp(phone: str, event: str, otp: str) -> bool:
    if not phone or not phone.strip():
        logger.warning("Shared truck OTP delivery skipped because customer phone is missing")
        return False
    return send_stop_otp(phone, event, otp)


def send_customer_pickup_otp(phone: str, otp: str) -> bool:
    """Deliver only the pickup code to the customer at pickup arrival."""
    return _send_customer_stop_otp(phone, "pickup", otp)


def send_customer_delivery_otp(phone: str, otp: str) -> bool:
    """Deliver only the drop code to the receiving customer at delivery arrival."""
    return _send_customer_stop_otp(phone, "delivery", otp)
