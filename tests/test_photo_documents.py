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


def test_small_file_that_unpacks_into_a_huge_image_is_refused_before_decoding():
    """12000x12000 PNG is ~450 KB on disk and ~780 MB in memory."""
    bomb = _image("PNG", size=(12000, 12000), mode="L")
    assert len(bomb) < 1_000_000

    with patch.object(Image.Image, "load", side_effect=AssertionError("pixels were unpacked")), \
            pytest.raises(UnreadableImageError):
        images_to_pdf([bomb])


def test_48_megapixel_phone_photo_is_accepted():
    assert len(_page_sizes(images_to_pdf([_image(size=(8000, 6000))]))) == 1


def test_pillow_bomb_warning_is_an_error_not_a_log_line():
    with patch.object(Image, "MAX_IMAGE_PIXELS", 1000), pytest.raises(UnreadableImageError):
        images_to_pdf([_image(size=(40, 30))])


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


# ── Global: a photo is saved as a signed PDF once the contractor confirms ──

@pytest.fixture
def world():
    """A global contractor with one document awaiting a signature; Drive and the invoices sheet are fakes."""
    with patch(f"{MOD}.prev_month", return_value="2026-07"), \
            patch(f"{MOD}.load_all_contractors", return_value=[]), \
            patch(f"{MOD}.find_contractor_by_telegram_id") as find, \
            patch(f"{MOD}.load_invoices") as invoices, \
            patch(f"{MOD}.DriveGateway") as drive, \
            patch(f"{MOD}.update_invoice_status") as status:
        contractor = _global()
        find.return_value = contractor
        invoices.return_value = [_invoice("2026-08")]
        drive.return_value.upload_invoice_pdf.return_value = "https://drive/signed"
        yield SimpleNamespace(contractor=contractor, invoices=invoices, status=status,
                              upload=drive.return_value.upload_invoice_pdf)


CTX = {"user_id": 42, "admin_ids": [ADMIN]}


def _photo(fmt="JPEG", **extra):
    return {"file_b64": _b64(_image(fmt)), "mime": "image/jpeg", "filename": "photo_abc.jpg", **extra}


def _buttons(result):
    return [(b["text"], b["data"]) for m in result["messages"] for row in m.get("keyboard", []) for b in row]


def _press(asked, data):
    return handle("signed_month_callback", {"callback_data": data}, {**CTX, "fsm_data": asked["fsm_data"]})


def test_photo_from_global_is_not_saved_until_confirmed(world):
    asked = handle("document", _photo(), CTX)

    assert asked["messages"][0]["text"] == "Это подписанный документ за 2026-08?"
    assert _buttons(asked) == [("Да", "signed:2026-08"), ("Нет", "signed:no")]
    assert "side_messages" not in asked
    world.upload.assert_not_called()
    world.status.assert_not_called()


def test_confirmed_photo_is_saved_as_signed_pdf(world):
    result = _press(handle("document", _photo(), CTX), "signed:2026-08")

    (saved_for, month, filename, content), _kwargs = world.upload.call_args
    assert (saved_for, month, filename) == (world.contractor, "2026-08", "Author+Signed.pdf")
    assert len(_page_sizes(content)) == 1
    world.status.assert_called_once_with("c1", "2026-08", InvoiceStatus.SIGNED)
    assert result["messages"][0]["text"] == "Спасибо! Документ получен."
    assert result["side_messages"][0]["data"]["drive_link"] == "https://drive/signed"
    assert result["fsm_data"] == {}


def test_photo_that_is_not_a_signed_document_saves_nothing(world):
    """A screenshot or a question sent as a photo must not mark the invoice signed."""
    result = _press(handle("document", _photo(), CTX), "signed:no")

    world.upload.assert_not_called()
    world.status.assert_not_called()
    assert "не сохраняю" in result["messages"][0]["text"]
    assert "side_messages" not in result
    assert result["fsm_data"] == {}


def test_photo_with_nothing_awaiting_signature_is_not_saved_to_prev_month(world):
    world.invoices.return_value = [_invoice("2026-08", InvoiceStatus.SIGNED)]

    result = handle("document", _photo(), CTX)

    world.upload.assert_not_called()
    world.status.assert_not_called()
    assert "нет документа, ожидающего подписи" in result["messages"][0]["text"]
    assert "фотографией" in result["messages"][0]["text"]
    assert "side_messages" not in result
    assert "fsm_data" not in result


def test_pdf_with_one_sent_document_is_saved_without_a_question(world):
    handle("document", {"file_b64": "cGRm", "mime": "application/pdf", "filename": "s.pdf"}, CTX)

    world.upload.assert_called_once_with(world.contractor, "2026-08", "s.pdf", b"pdf")
    world.status.assert_called_once_with("c1", "2026-08", InvoiceStatus.SIGNED)


def test_heic_sent_as_file_is_a_photo_too(world):
    payload = {"file_b64": _b64(_image("HEIF")), "mime": "application/octet-stream", "filename": "IMG_0042.HEIC"}

    _press(handle("document", payload, CTX), "signed:2026-08")

    assert len(_page_sizes(world.upload.call_args.args[3])) == 1
    world.status.assert_called_once_with("c1", "2026-08", InvoiceStatus.SIGNED)


def test_album_from_global_is_one_pdf_with_a_page_per_photo(world):
    album = _photo(more_files_b64=[_b64(_image()), _b64(_image())])

    _press(handle("document", album, CTX), "signed:2026-08")

    world.upload.assert_called_once()
    assert len(_page_sizes(world.upload.call_args.args[3])) == 3


def test_photo_with_two_sent_documents_asks_which_one_or_none(world):
    world.invoices.return_value = [_invoice("2026-10"), _invoice("2026-11")]

    asked = handle("document", _photo(), CTX)

    assert [data for _text, data in _buttons(asked)] == ["signed:2026-10", "signed:2026-11", "signed:no"]
    world.upload.assert_not_called()

    _press(asked, "signed:2026-11")

    (saved_for, month, filename, _content), _kwargs = world.upload.call_args
    assert (saved_for, month, filename) == (world.contractor, "2026-11", "Author+Signed.pdf")
    world.status.assert_called_once_with("c1", "2026-11", InvoiceStatus.SIGNED)


def test_pdf_with_two_sent_documents_has_no_extra_button(world):
    world.invoices.return_value = [_invoice("2026-10"), _invoice("2026-11")]

    asked = handle("document", {"file_b64": "cGRm", "mime": "application/pdf", "filename": "s.pdf"}, CTX)

    assert [data for _text, data in _buttons(asked)] == ["signed:2026-10", "signed:2026-11"]


def test_broken_photo_from_global_saves_nothing_and_asks_again(world):
    payload = {"file_b64": _b64(b"not an image"), "mime": "image/jpeg", "filename": "photo_abc.jpg"}

    result = handle("document", payload, CTX)

    assert "другое фото" in result["messages"][0]["text"]
    assert "side_messages" not in result
    assert "fsm_data" not in result
    world.upload.assert_not_called()
    world.status.assert_not_called()


def test_word_file_from_global_is_still_declined(world):
    result = handle("document", {"file_b64": "ZG9j", "mime": "application/msword", "filename": "signed.doc"}, CTX)

    assert "PDF или фотографией" in result["messages"][0]["text"]
    world.upload.assert_not_called()
    world.status.assert_not_called()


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
