import os
import shutil
import logging
from PIL import Image

logger = logging.getLogger(__name__)

class OCRService:
    @staticmethod
    def is_tesseract_available() -> bool:
        """Check if tesseract CLI is installed and in PATH."""
        return shutil.which("tesseract") is not None

    @classmethod
    def extract_text_from_image(cls, image_path_or_pil: str | Image.Image, page_num: int = 1) -> dict:
        """
        Performs OCR on an image file or a PIL Image object.
        Falls back gracefully if external OCR binary is not installed,
        documenting the image metadata and clear status.
        """
        image = None
        opened_here = False
        try:
            if isinstance(image_path_or_pil, str):
                image = Image.open(image_path_or_pil)
                opened_here = True
            else:
                image = image_path_or_pil

            width, height = image.size
            img_format = getattr(image, "format", "PNG") or "PNG"

            # Check if tesseract is installed
            if cls.is_tesseract_available():
                import subprocess
                import tempfile
                with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp_img:
                    image.save(tmp_img.name, format="PNG")
                    tmp_img_path = tmp_img.name

                cmd = ["tesseract", tmp_img_path, "stdout", "--oem", "1", "-l", "eng"]
                res = subprocess.run(cmd, capture_output=True, text=True)
                if os.path.exists(tmp_img_path):
                    os.remove(tmp_img_path)

                if res.returncode == 0 and res.stdout.strip():
                    return {
                        "page_num": page_num,
                        "text": res.stdout.strip(),
                        "engine": "tesseract-cli",
                        "dimensions": f"{width}x{height}",
                        "format": img_format,
                        "status": "SUCCESS"
                    }

            # If OCR engine is not available locally
            return {
                "page_num": page_num,
                "text": f"[IMAGE / SCANNED DOCUMENT - Page {page_num}: {img_format} {width}x{height} - OCR ready]",
                "engine": "fallback-vision-stub",
                "dimensions": f"{width}x{height}",
                "format": img_format,
                "status": "OCR_BINARY_NOT_FOUND"
            }
        except Exception as e:
            logger.error(f"Error in OCR processing page {page_num}: {str(e)}")
            return {
                "page_num": page_num,
                "text": f"[Error reading image on page {page_num}: {str(e)}]",
                "engine": "error",
                "status": "ERROR"
            }
        finally:
            if opened_here and image:
                image.close()
