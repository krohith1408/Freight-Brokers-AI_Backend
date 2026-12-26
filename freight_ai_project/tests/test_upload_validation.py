import asyncio
from tempfile import SpooledTemporaryFile

import pytest
from fastapi import HTTPException
from starlette.datastructures import UploadFile

from app.services.csv_upload import read_validated_csv
from app.services.file_storage import FileStorageService
from app.routers.rfq import upload_csv_rfqs_and_send, upload_rfq_file


def upload(name: str, content: bytes) -> UploadFile:
    stream = SpooledTemporaryFile(max_size=1024 * 1024, mode="w+b")
    stream.write(content)
    stream.seek(0)
    return UploadFile(filename=name, file=stream)


def test_csv_upload_rejects_unknown_columns():
    file = upload("rfqs.csv", b"customer_email,unrecognized_field\na@b.test,x\n")
    with pytest.raises(HTTPException) as exc:
        asyncio.run(read_validated_csv(
            file,
            allowed_columns={"customer_email", "origin_city"},
            require_any_columns={"customer_email", "origin_city"},
        ))
    assert exc.value.status_code == 422
    assert "unrecognized_field" in exc.value.detail


def test_csv_upload_requires_its_expected_columns():
    file = upload("rates.csv", b"equipment_type,carrier_cost\nDry Van,1000\n")
    with pytest.raises(HTTPException) as exc:
        asyncio.run(read_validated_csv(
            file,
            allowed_columns={"equipment_type", "carrier_cost", "customer_rate"},
            required_columns={"equipment_type", "carrier_cost", "customer_rate"},
        ))
    assert exc.value.status_code == 422
    assert "customer_rate" in exc.value.detail


def test_csv_upload_rejects_non_csv_filename():
    file = upload("rfqs.txt", b"customer_email\na@b.test\n")
    with pytest.raises(HTTPException) as exc:
        asyncio.run(read_validated_csv(file, allowed_columns={"customer_email"}))
    assert exc.value.status_code == 415


def test_upload_rejects_bytes_that_do_not_match_extension():
    file = upload("shipment.pdf", b"this is a text file, not a PDF")
    with pytest.raises(HTTPException) as exc:
        asyncio.run(FileStorageService.validate_content(file, ".pdf"))
    assert exc.value.status_code == 415


def test_manual_rfq_upload_rejects_mislabeled_pdf_before_database_write():
    file = upload("shipment.pdf", b"customer_email,not_a_pdf\na@b.test,wrong format\n")
    with pytest.raises(HTTPException) as exc:
        asyncio.run(upload_rfq_file(file, db=None))
    assert exc.value.status_code == 415


def test_rfq_csv_endpoint_rejects_unrecognized_columns_before_database_write():
    file = upload("rfqs.csv", b"customer_email,unrecognized_field\na@b.test,x\n")
    with pytest.raises(HTTPException) as exc:
        asyncio.run(upload_csv_rfqs_and_send(file, db=None))
    assert exc.value.status_code == 422


def test_valid_csv_upload_normalizes_header_whitespace_and_case():
    file = upload("rfqs.csv", b" Customer_Email , origin_city \na@b.test,Chicago\n")
    headers, rows = asyncio.run(read_validated_csv(
        file,
        allowed_columns={"customer_email", "origin_city"},
        require_any_columns={"customer_email", "origin_city"},
    ))
    assert headers == ["customer_email", "origin_city"]
    assert rows == [{"customer_email": "a@b.test", "origin_city": "Chicago"}]
