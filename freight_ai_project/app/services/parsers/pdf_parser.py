import pypdfium2 as pdfium
from app.services.parsers.ocr_service import OCRService

class PDFParser:
    @staticmethod
    def parse_pdf_file(file_path: str) -> dict:
        """
        Parses a PDF file. Extracts text page by page.
        If a page contains little or no text (scanned PDF), renders the page
        and routes it to the OCR service, mapping extracted text back to the page.
        """
        doc = pdfium.PdfDocument(file_path)
        total_pages = len(doc)
        pages_data = []
        full_text_parts = []

        for page_idx in range(total_pages):
            page_num = page_idx + 1
            page = doc[page_idx]
            
            # Extract native text
            textpage = page.get_textpage()
            page_text = textpage.get_text_bounded().strip()

            is_scanned = len(page_text) < 30  # threshold for scanned page

            if is_scanned:
                # Render to image and perform OCR
                pil_image = page.render(scale=2).to_pil()
                ocr_result = OCRService.extract_text_from_image(pil_image, page_num=page_num)
                extracted_page_text = ocr_result["text"]
                ocr_engine = ocr_result.get("engine")
            else:
                extracted_page_text = page_text
                ocr_engine = "native-pdf-text"

            pages_data.append({
                "page_num": page_num,
                "text": extracted_page_text,
                "is_scanned": is_scanned,
                "engine": ocr_engine
            })

            full_text_parts.append(f"--- PAGE {page_num} ---\n{extracted_page_text}")

        doc.close()

        full_text = "\n\n".join(full_text_parts).strip()
        return {
            "source_format": "PDF",
            "total_pages": total_pages,
            "pages": pages_data,
            "full_text": full_text
        }
