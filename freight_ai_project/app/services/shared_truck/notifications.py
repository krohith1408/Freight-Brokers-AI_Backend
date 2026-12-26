"""Private customer delivery for shared-truck pickup and drop verification codes."""
import logging

import httpx

from app.config import settings

logger = logging.getLogger(__name__)

_PROD_ENVS = {"production", "prod"}


def _is_production() -> bool:
    return (settings.ENVIRONMENT or "").strip().casefold() in _PROD_ENVS


def validate_sms_configuration() -> None:
    """Fail startup in production when SMS credentials are missing or fake sender is enabled."""
    if not _is_production():
        return
    if settings.SHARED_TRUCK_SMS_FAKE_LOCAL:
        raise RuntimeError("SHARED_TRUCK_SMS_FAKE_LOCAL is not allowed in production")
    account = settings.SHARED_TRUCK_SMS_ACCOUNT_SID
    token = settings.SHARED_TRUCK_SMS_AUTH_TOKEN
    sender = settings.SHARED_TRUCK_SMS_FROM
    if not all((account, token, sender)):
        raise RuntimeError(
            "Production startup requires SHARED_TRUCK_SMS_ACCOUNT_SID, "
            "SHARED_TRUCK_SMS_AUTH_TOKEN, and SHARED_TRUCK_SMS_FROM"
        )


def send_stop_otp(phone: str, event: str, otp: str) -> bool:
    """Send a stop code to one customer's phone through Twilio, or a safe fake sender locally.

    Code contents are never logged.
    """
    account = settings.SHARED_TRUCK_SMS_ACCOUNT_SID
    token = settings.SHARED_TRUCK_SMS_AUTH_TOKEN
    sender = settings.SHARED_TRUCK_SMS_FROM
    if not all((account, token, sender)):
        if settings.SHARED_TRUCK_SMS_FAKE_LOCAL and not _is_production():
            logger.info("Fake local SMS sent for shared-truck %s event", event)
            return True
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


def send_transfer_handover_otp(phone: str, otp: str) -> bool:
    """Deliver a one-time breakdown transfer handover code privately."""
    return _send_customer_stop_otp(phone, "transfer_handover", otp)
