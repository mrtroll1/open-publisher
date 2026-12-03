"""A photo of the signed page is accepted like a signed PDF (REP-110)."""

import asyncio
import base64
import io
import os
import re
import sys
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from PIL import Image

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src", "client"))

from telegram_bot import albums

from backend.interact import handle
from backend.interact.images import UnreadableImageError, images_to_pdf, is_image
from backend.models import Currency, GlobalContractor, Invoice, InvoiceStatus, RoleCode, SamozanyatyContractor

ADMIN = 1
MOD = "backend.interact.contractor"


def _image(fmt="JPEG", size=(400, 300), mode="RGB", **save) -> bytes:
    out = io.BytesIO()
    Image.new(mode, size, "red").save(out, fmt, **save)
    return out.getvalue()


def _b64(content: bytes) -> str:
    return base64.b64encode(content).decode()


def _page_sizes(pdf: bytes) -> list[tuple[float, float]]:
    assert pdf.startswith(b"%PDF")
    return [(float(w), float(h)) for w, h in re.findall(rb"/MediaBox \[ ?0 0 ([\d.]+) ([\d.]+) ?\]", pdf)]


def _invoice(month, status=InvoiceStatus.SENT, receipt_url=""):
    return Invoice(contractor_id="c1", invoice_number=1, month=month, amount=Decimal(100),
                   currency=Currency.EUR, status=status, receipt_url=receipt_url)


def _global():
    return GlobalContractor(
        id="c1", email="a@b.c", bank_name="Bank", bank_account="DE00", mags="", invoice_number=1,
        telegram="42", secret_code="x", name_en="Author", address="Berlin", swift="BELADEBE")


def _samozanyaty():
    return SamozanyatyContractor(
        id="c1", aliases=[], role_code=RoleCode.AUTHOR, is_photographer=False,
        email="t@x.com", bank_name="Bank", bank_account="123", mags="",
        invoice_number=1, telegram="42", secret_code="ABC",
        name_ru="Тест", address="Addr", passport_series="1234",
        passport_number="567890", inn="123456789012", bik="044525225",
        corr_account="30101810400000000225")


# ── Conversion ───────────────────────────────────────────────────────


@pytest.mark.parametrize("fmt", ["JPEG", "PNG", "HEIF", "WEBP"])
def test_image_becomes_a_one_page_pdf(fmt):
    assert len(_page_sizes(images_to_pdf([_image(fmt)]))) == 1


def test_several_images_become_pages_in_the_given_order():
    sizes = _page_sizes(images_to_pdf([_image(size=(400, 300)), _image(size=(300, 400))]))

    assert len(sizes) == 2
    assert sizes[0][0] > sizes[0][1]
    assert sizes[1][0] < sizes[1][1]


def test_transparent_png_is_put_on_white():
    images_to_pdf([_image("PNG", mode="RGBA")])


def test_photo_taken_sideways_is_turned_as_the_phone_shows_it():
    exif = Image.Exif()
    exif[0x0112] = 6  # rotated 90°: stored landscape, shown portrait
    width, height = _page_sizes(images_to_pdf([_image(size=(400, 300), exif=exif)]))[0]

    assert width < height


def test_huge_photo_is_scaled_down():
    small = images_to_pdf([_image(size=(2400, 1800), quality=95)])
    huge = images_to_pdf([_image(size=(6000, 4500), quality=95)])

    assert len(huge) < len(small) * 1.2


def test_broken_image_is_reported_not_saved():
    with pytest.raises(UnreadableImageError):
        images_to_pdf([b"not an image"])


@pytest.mark.parametrize(("mime", "filename", "expected"), [
    ("image/jpeg", "photo.jpg", True),
    ("image/png", "scan", True),
    ("application/octet-stream", "IMG_0042.HEIC", True),
    ("", "page.heif", True),
    ("application/pdf", "signed.pdf", False),
    ("application/vnd.openxmlformats-officedocument.wordprocessingml.document", "signed.docx", False),
    ("", "document", False),
])
def test_is_image_by_mime_or_extension(mime, filename, expected):
    assert is_image(mime, filename) is expected


# ── Global: photo goes the way of a signed PDF ───────────────────────


@patch(f"{MOD}.update_invoice_status")
@patch(f"{MOD}.DriveGateway")
@patch(f"{MOD}.load_invoices")
@patch(f"{MOD}.load_all_contractors", return_value=[])
@patch(f"{MOD}.find_contractor_by_telegram_id")
def test_photo_from_global_is_saved_as_signed_pdf(mock_find, _, mock_invoices, mock_drive, mock_status):
    contractor = _global()
    mock_find.return_value = contractor
    mock_invoices.return_value = [_invoice("2026-08")]
    mock_drive.return_value.upload_invoice_pdf.return_value = "https://drive/signed"
    payload = {"file_b64": _b64(_image()), "mime": "image/jpeg", "filename": "photo_abc.jpg"}

    result = handle("document", payload, {"user_id": 42, "admin_ids": [ADMIN]})

    (saved_for, month, filename, content), _kwargs = mock_drive.return_value.upload_invoice_pdf.call_args
    assert (saved_for, month, filename) == (contractor, "2026-08", "Author+Signed.pdf")
    assert len(_page_sizes(content)) == 1
    mock_status.assert_called_once_with("c1", "2026-08", InvoiceStatus.SIGNED)
    assert result["messages"][0]["text"] == "Спасибо! Документ получен."
    assert result["side_messages"][0]["data"]["drive_link"] == "https://drive/signed"


@patch(f"{MOD}.update_invoice_status")
@patch(f"{MOD}.DriveGateway")
@patch(f"{MOD}.load_invoices")
@patch(f"{MOD}.load_all_contractors", return_value=[])
@patch(f"{MOD}.find_contractor_by_telegram_id")
def test_heic_sent_as_file_is_saved_as_signed_pdf(mock_find, _, mock_invoices, mock_drive, mock_status):
    mock_find.return_value = _global()
    mock_invoices.return_value = [_invoice("2026-08")]
    payload = {"file_b64": _b64(_image("HEIF")), "mime": "application/octet-stream", "filename": "IMG_0042.HEIC"}

    handle("document", payload, {"user_id": 42})

    content = mock_drive.return_value.upload_invoice_pdf.call_args.args[3]
    assert len(_page_sizes(content)) == 1
    mock_status.assert_called_once_with("c1", "2026-08", InvoiceStatus.SIGNED)


@patch(f"{MOD}.update_invoice_status")
@patch(f"{MOD}.DriveGateway")
@patch(f"{MOD}.load_invoices")
@patch(f"{MOD}.load_all_contractors", return_value=[])
@patch(f"{MOD}.find_contractor_by_telegram_id")
def test_album_from_global_is_one_pdf_with_a_page_per_photo(mock_find, _, mock_invoices, mock_drive, mock_status):
    mock_find.return_value = _global()
    mock_invoices.return_value = [_invoice("2026-08")]
    payload = {"file_b64": _b64(_image()), "more_files_b64": [_b64(_image()), _b64(_image())],
               "mime": "image/jpeg", "filename": "photo_abc.jpg"}

    handle("document", payload, {"user_id": 42})

    mock_drive.return_value.upload_invoice_pdf.assert_called_once()
    assert len(_page_sizes(mock_drive.return_value.upload_invoice_pdf.call_args.args[3])) == 3
    mock_status.assert_called_once_with("c1", "2026-08", InvoiceStatus.SIGNED)


@patch(f"{MOD}.update_invoice_status")
@patch(f"{MOD}.DriveGateway")
@patch(f"{MOD}.load_invoices")
@patch(f"{MOD}.load_all_contractors", return_value=[])
@patch(f"{MOD}.find_contractor_by_telegram_id")
def test_photo_with_two_sent_documents_asks_which_one_then_saves_the_pdf(
        mock_find, _, mock_invoices, mock_drive, mock_status):
    contractor = _global()
    mock_find.return_value = contractor
    mock_invoices.return_value = [_invoice("2026-10"), _invoice("2026-11")]
    payload = {"file_b64": _b64(_image()), "mime": "image/jpeg", "filename": "photo_abc.jpg"}

    asked = handle("document", payload, {"user_id": 42, "admin_ids": [ADMIN]})

    assert [b["data"] for row in asked["messages"][0]["keyboard"] for b in row] == ["signed:2026-10", "signed:2026-11"]
    pending = asked["fsm_data"]["pending_signed"]
    assert pending["filename"] == "Author+Signed.pdf"
    mock_drive.return_value.upload_invoice_pdf.assert_not_called()

    handle("signed_month_callback", {"callback_data": "signed:2026-11"},
           {"user_id": 42, "admin_ids": [ADMIN], "fsm_data": asked["fsm_data"]})

    (saved_for, month, filename, content), _kwargs = mock_drive.return_value.upload_invoice_pdf.call_args
    assert (saved_for, month, filename) == (contractor, "2026-11", "Author+Signed.pdf")
    assert len(_page_sizes(content)) == 1
    mock_status.assert_called_once_with("c1", "2026-11", InvoiceStatus.SIGNED)


@patch(f"{MOD}.update_invoice_status")
@patch(f"{MOD}.DriveGateway")
@patch(f"{MOD}.load_invoices")
@patch(f"{MOD}.load_all_contractors", return_value=[])
@patch(f"{MOD}.find_contractor_by_telegram_id")
def test_broken_photo_from_global_saves_nothing_and_asks_again(mock_find, _, mock_invoices, mock_drive, mock_status):
    mock_find.return_value = _global()
    mock_invoices.return_value = [_invoice("2026-08")]
    payload = {"file_b64": _b64(b"not an image"), "mime": "image/jpeg", "filename": "photo_abc.jpg"}

    result = handle("document", payload, {"user_id": 42, "admin_ids": [ADMIN]})

    assert "другое фото" in result["messages"][0]["text"]
    assert "side_messages" not in result
    mock_drive.return_value.upload_invoice_pdf.assert_not_called()
    mock_status.assert_not_called()


@patch(f"{MOD}.update_invoice_status")
@patch(f"{MOD}.DriveGateway")
@patch(f"{MOD}.load_invoices")
@patch(f"{MOD}.load_all_contractors", return_value=[])
@patch(f"{MOD}.find_contractor_by_telegram_id")
def test_word_file_from_global_is_still_declined(mock_find, _, mock_invoices, mock_drive, mock_status):
    mock_find.return_value = _global()
    mock_invoices.return_value = [_invoice("2026-08")]
    payload = {"file_b64": "ZG9j", "mime": "application/msword", "filename": "signed.doc"}

    result = handle("document", payload, {"user_id": 42})

    assert "PDF или фотографией" in result["messages"][0]["text"]
    mock_drive.return_value.upload_invoice_pdf.assert_not_called()
    mock_status.assert_not_called()


# ── Samozanyaty: a single photo is a receipt as before, an album is one file ──


@patch(f"{MOD}.update_receipt_url")
@patch(f"{MOD}.DriveGateway")
@patch(f"{MOD}.load_invoices")
@patch(f"{MOD}.load_all_contractors", return_value=[])
@patch(f"{MOD}.find_contractor_by_telegram_id")
def test_single_receipt_photo_is_kept_as_the_photo(mock_find, _, mock_invoices, mock_drive, __):
    mock_find.return_value = _samozanyaty()
    mock_invoices.return_value = [_invoice("2026-08")]
    photo = _image()

    handle("document", {"file_b64": _b64(photo), "mime": "image/jpeg", "filename": "photo_abc.jpg"}, {"user_id": 42})

    _contractor, month, filename, content, mime = mock_drive.return_value.upload_receipt.call_args.args
    assert (month, filename, content, mime) == ("2026-08", "Receipt_Тест_2026-08.jpg", photo, "image/jpeg")


@patch(f"{MOD}.update_receipt_url")
@patch(f"{MOD}.DriveGateway")
@patch(f"{MOD}.load_invoices")
@patch(f"{MOD}.load_all_contractors", return_value=[])
@patch(f"{MOD}.find_contractor_by_telegram_id")
def test_receipt_album_is_saved_once_as_one_pdf(mock_find, _, mock_invoices, mock_drive, __):
    mock_find.return_value = _samozanyaty()
    mock_invoices.return_value = [_invoice("2026-08")]
    payload = {"file_b64": _b64(_image()), "more_files_b64": [_b64(_image())],
               "mime": "image/jpeg", "filename": "photo_abc.jpg"}

    handle("document", payload, {"user_id": 42})

    mock_drive.return_value.upload_receipt.assert_called_once()
    _contractor, month, filename, content, mime = mock_drive.return_value.upload_receipt.call_args.args
    assert (month, filename, mime) == ("2026-08", "Receipt_Тест_2026-08.pdf", "application/pdf")
    assert len(_page_sizes(content)) == 2


# ── Bot: an album is handled once ────────────────────────────────────


def _message(message_id, group=None, chat_id=42):
    return SimpleNamespace(message_id=message_id, media_group_id=group, chat=SimpleNamespace(id=chat_id))


async def _gather_all(messages):
    return await asyncio.gather(*(albums.gather_album(m) for m in messages))


@patch.object(albums, "ALBUM_WAIT_SECONDS", 0.01)
def test_single_photo_is_handled_at_once():
    message = _message(1)

    assert asyncio.run(albums.gather_album(message)) == [message]


@patch.object(albums, "ALBUM_WAIT_SECONDS", 0.01)
def test_album_goes_to_its_first_message_in_the_order_sent():
    first, second, third = _message(10, "g"), _message(12, "g"), _message(11, "g")

    results = asyncio.run(_gather_all([first, second, third]))

    assert results == [[first, third, second], [], []]
    assert albums._pending == {}


@patch.object(albums, "ALBUM_WAIT_SECONDS", 0.01)
def test_albums_of_different_chats_do_not_mix():
    mine, theirs = _message(10, "g", chat_id=42), _message(11, "g", chat_id=43)

    assert asyncio.run(_gather_all([mine, theirs])) == [[mine], [theirs]]
