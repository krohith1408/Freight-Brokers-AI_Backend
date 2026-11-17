import os
import hashlib
import uuid
import aiofiles
from fastapi import UploadFile, HTTPException, status
from app.config import settings

class FileStorageService:
    @staticmethod
    def validate_file(file: UploadFile) -> str:
        """Validate filename and file extension."""
        if not file.filename:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Uploaded file must have a valid filename."
            )
        
        _, ext = os.path.splitext(file.filename.lower())
        if ext not in settings.ALLOWED_EXTENSIONS:
            allowed = ", ".join(sorted(settings.ALLOWED_EXTENSIONS))
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"File extension '{ext}' is not supported. Supported extensions: {allowed}"
            )
        return ext

    @staticmethod
    async def save_upload_file(file: UploadFile) -> dict:
        """
        Saves the uploaded file to disk securely, computing hash and returning file metadata.
        """
        ext = FileStorageService.validate_file(file)
        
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
