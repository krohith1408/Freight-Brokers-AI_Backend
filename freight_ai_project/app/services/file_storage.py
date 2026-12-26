import os
import hashlib
import uuid
from email import policy
from email.parser import BytesParser
from io import BytesIO
from pathlib import Path
import aiofiles
from fastapi import UploadFile, HTTPException, status
from PIL import Image
from app.config import settings

class FileStorageService:
    @staticmethod
    def validate_file(file: UploadFile, allowed_extensions=None) -> str:
        """Validate filename and the extension supported by this upload endpoint."""
        if not file.filename:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Uploaded file must have a valid filename."
            )
        
        _, ext = os.path.splitext(file.filename.lower())
        allowed_extensions = set(allowed_extensions or (settings.ALLOWED_EXTENSIONS - {".csv"}))
        if ext not in allowed_extensions:
            allowed = ", ".join(sorted(allowed_extensions))
            raise HTTPException(
                status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                detail=f"File extension '{ext}' is not supported. Supported extensions: {allowed}"
            )
        return ext

    @staticmethod
    async def validate_content(file: UploadFile, ext: str) -> None:
        """Reject files whose bytes do not match their declared upload format."""
        content = await file.read(settings.MAX_FILE_SIZE_BYTES + 1)
        await file.seek(0)
        if not content:
            raise HTTPException(status_code=400, detail="Uploaded file is empty.")
        if len(content) > settings.MAX_FILE_SIZE_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"File size exceeds maximum allowed limit of {settings.MAX_FILE_SIZE_BYTES // (1024 * 1024)}MB.",
            )

        valid = False
        if ext == ".pdf":
            valid = b"%PDF-" in content[:1024]
        elif ext in {".jpg", ".jpeg", ".png", ".webp", ".tiff", ".bmp"}:
            try:
                with Image.open(BytesIO(content)) as image:
                    image.verify()
                valid = True
            except Exception:
                valid = False
        elif ext == ".msg":
            valid = content.startswith(bytes.fromhex("D0CF11E0A1B11AE1"))
        elif ext == ".eml":
            try:
                message = BytesParser(policy=policy.default).parsebytes(content)
                valid = any(name in message for name in ("From", "To", "Subject", "Date", "Message-ID"))
            except Exception:
                valid = False
        elif ext == ".txt":
            try:
                content.decode("utf-8-sig")
                valid = b"\x00" not in content
            except UnicodeDecodeError:
                valid = False

        if not valid:
            label = Path(file.filename or "").suffix.lower()
            raise HTTPException(
                status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                detail=f"File content does not match the '{label}' extension. Upload a valid file of the selected type.",
            )

    @staticmethod
    async def save_upload_file(file: UploadFile, allowed_extensions=None) -> dict:
        """
        Saves the uploaded file to disk securely, computing hash and returning file metadata.
        """
        ext = FileStorageService.validate_file(file, allowed_extensions)
        await FileStorageService.validate_content(file, ext)
        
        # Generate safe unique filename
        file_uuid = str(uuid.uuid4())
        safe_filename = f"{file_uuid}{ext}"
        destination_path = os.path.join(settings.UPLOAD_DIR, safe_filename)

        sha256 = hashlib.sha256()
        total_size = 0

        # Read in chunks and write to destination
        async with aiofiles.open(destination_path, "wb") as out_file:
            while chunk := await file.read(1024 * 1024):  # 1MB chunks
                total_size += len(chunk)
                if total_size > settings.MAX_FILE_SIZE_BYTES:
                    # Clean up file on limit exceed
                    await out_file.close()
                    if os.path.exists(destination_path):
                        os.remove(destination_path)
                    raise HTTPException(
                        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                        detail=f"File size exceeds maximum allowed limit of {settings.MAX_FILE_SIZE_BYTES // (1024 * 1024)}MB."
                    )
                sha256.update(chunk)
                await out_file.write(chunk)

        # Reset pointer in case file object is reused
        await file.seek(0)

        return {
            "id": file_uuid,
            "original_filename": file.filename,
            "stored_path": destination_path,
            "file_size_bytes": total_size,
            "mime_type": file.content_type or "application/octet-stream",
            "file_hash_sha256": sha256.hexdigest(),
            "extension": ext
        }
