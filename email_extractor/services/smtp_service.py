import smtplib, ssl
from email.message import EmailMessage
from email.utils import make_msgid
from app.config import settings

class MailSendError(RuntimeError): pass

def send_email(to, subject, text, html=None, cc=None, bcc=None, attachments=None, in_reply_to=None, message_id=None):
    if not settings.EMAIL_ADDRESS: raise MailSendError("EMAIL_ADDRESS is not configured")
    msg = EmailMessage()
    msg["From"] = settings.EMAIL_ADDRESS
    msg["To"] = ", ".join(to)
    message_id = message_id or make_msgid()
    msg["Message-ID"] = message_id
    if cc: msg["Cc"] = ", ".join(cc)
    msg["Subject"] = subject
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = in_reply_to
    msg.set_content(text)
    if html: msg.add_alternative(html, subtype="html")
    recipients = list(to) + list(cc or []) + list(bcc or [])
    for item in attachments or []:
        name, mime, data = item["filename"], item["mime_type"], item["content"]
        major, _, minor = mime.partition("/")
        msg.add_attachment(data, maintype=major or "application", subtype=minor or "octet-stream", filename=name)
    try:
        with smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=30) as server:
            server.ehlo()
            if settings.SMTP_USE_TLS: server.starttls(context=ssl.create_default_context()); server.ehlo()
            if settings.EMAIL_AUTH_METHOD == "oauth2":
                if not settings.EMAIL_OAUTH_ACCESS_TOKEN:
                    raise MailSendError("EMAIL_OAUTH_ACCESS_TOKEN is not configured")
                auth = f"user={settings.EMAIL_ADDRESS}\x01auth=Bearer {settings.EMAIL_OAUTH_ACCESS_TOKEN}\x01\x01".encode()
                server.auth("XOAUTH2", lambda challenge=None: auth)
            else:
                if not settings.EMAIL_APP_PASSWORD: raise MailSendError("EMAIL_APP_PASSWORD is not configured")
                server.login(settings.EMAIL_ADDRESS, settings.EMAIL_APP_PASSWORD)
            server.send_message(msg, to_addrs=recipients)
    except (smtplib.SMTPException, OSError) as exc:
        raise MailSendError("SMTP delivery failed") from exc
    return {"sent": True, "recipient_count": len(recipients), "message_id": message_id}
