import os
import email
from email import policy
from email.parser import BytesParser
from bs4 import BeautifulSoup
import olefile

class EmailParser:
    @staticmethod
    def parse_eml_file(file_path: str) -> dict:
        """
        Parses a standard .eml (RFC 822) file.
        Extracts sender information, subject, date, body, and attached files.
        """
        with open(file_path, "rb") as f:
            msg = BytesParser(policy=policy.default).parse(f)

        subject = msg.get("Subject", "")
        sender = msg.get("From", "")
        recipient = msg.get("To", "")
        date_str = msg.get("Date", "")

        # Parse sender name and email
        sender_name, sender_email = EmailParser._split_address(sender)

        body_text_parts = []
        body_html_parts = []
        attachments = []

        if msg.is_multipart():
            for part in msg.walk():
                content_type = part.get_content_type()
                content_disposition = str(part.get("Content-Disposition", ""))

                if "attachment" in content_disposition:
                    filename = part.get_filename() or "unnamed_attachment"
                    payload = part.get_payload(decode=True)
                    attachments.append({
                        "filename": filename,
                        "content_type": content_type,
                        "data": payload
                    })
                elif content_type == "text/plain":
                    charset = part.get_content_charset() or "utf-8"
                    payload = part.get_payload(decode=True)
                    if payload:
                        try:
                            body_text_parts.append(payload.decode(charset, errors="replace"))
                        except Exception:
                            body_text_parts.append(payload.decode("utf-8", errors="replace"))
                elif content_type == "text/html":
                    charset = part.get_content_charset() or "utf-8"
                    payload = part.get_payload(decode=True)
                    if payload:
                        try:
                            body_html_parts.append(payload.decode(charset, errors="replace"))
                        except Exception:
                            body_html_parts.append(payload.decode("utf-8", errors="replace"))
        else:
            payload = msg.get_payload(decode=True)
            if payload:
                text_content = payload.decode(msg.get_content_charset() or "utf-8", errors="replace")
                if msg.get_content_type() == "text/html":
                    body_html_parts.append(text_content)
                else:
                    body_text_parts.append(text_content)

        # Reconstruct body text
        if body_text_parts:
            body = "\n".join(body_text_parts).strip()
        elif body_html_parts:
            # Strip HTML tags
            soup = BeautifulSoup("\n".join(body_html_parts), "html.parser")
            body = soup.get_text(separator="\n").strip()
        else:
            body = ""

        full_text = f"Subject: {subject}\nFrom: {sender}\nTo: {recipient}\nDate: {date_str}\n\n{body}".strip()

        return {
            "source_format": "EML",
            "sender_raw": sender,
            "sender_name": sender_name,
            "sender_email": sender_email,
            "recipient": recipient,
            "subject": subject,
            "date": date_str,
            "body": body,
            "full_text": full_text,
            "attachments_count": len(attachments),
            "attachments": attachments
        }

    @staticmethod
    def parse_msg_file(file_path: str) -> dict:
        """
        Parses an Outlook .msg compound binary file using olefile.
        """
        if not olefile.isOleFile(file_path):
            # Fallback to plain text or standard parser
            return EmailParser.parse_eml_file(file_path)

        ole = olefile.OleFileIO(file_path)
        streams = ole.listdir()

        def read_stream(prefix_list):
            for path in streams:
                path_str = "/".join(path)
                for prefix in prefix_list:
                    if prefix.lower() in path_str.lower():
                        try:
                            stream = ole.openstream(path)
                            data = stream.read()
                            # Try unicode utf-16-le then utf-8
                            try:
                                return data.decode("utf-16-le").replace("\x00", "").strip()
                            except UnicodeDecodeError:
                                return data.decode("utf-8", errors="replace").replace("\x00", "").strip()
                        except Exception:
                            continue
            return ""

        subject = read_stream(["__substg1.0_0037001F", "__substg1.0_0037001E", "0037"])
        sender_name = read_stream(["__substg1.0_0C1A001F", "__substg1.0_0042001F", "0C1A", "0042"])
        sender_email = read_stream(["__substg1.0_0C1F001F", "__substg1.0_5D01001F", "0C1F", "5D01"])
        body = read_stream(["__substg1.0_1000001F", "__substg1.0_1000001E", "1000"])
        recipient = read_stream(["__substg1.0_0E04001F", "__substg1.0_0E02001F"])

        if not body:
            # Check for HTML body
            html_body = read_stream(["__substg1.0_10130102", "1013"])
            if html_body:
                soup = BeautifulSoup(html_body, "html.parser")
                body = soup.get_text(separator="\n").strip()

        ole.close()

        full_text = f"Subject: {subject}\nFrom: {sender_name} <{sender_email}>\nTo: {recipient}\n\n{body}".strip()

        return {
            "source_format": "MSG",
            "sender_raw": f"{sender_name} <{sender_email}>".strip(),
            "sender_name": sender_name or None,
            "sender_email": sender_email or None,
            "recipient": recipient or None,
            "subject": subject or "",
            "date": "",
            "body": body or "",
            "full_text": full_text,
            "attachments_count": 0,
            "attachments": []
        }

    @staticmethod
    def _split_address(addr_str: str) -> tuple[str, str]:
        """Splits 'John Doe <john@company.com>' into ('John Doe', 'john@company.com')."""
        if not addr_str:
            return "", ""
        import email.utils
        name, addr = email.utils.parseaddr(addr_str)
        return name.strip(), addr.strip()
