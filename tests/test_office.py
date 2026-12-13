"""Word, Excel and PowerPoint files attached to a task are read as text for Ask AI (files made with python-docx,
openpyxl and python-pptx)."""
from pathlib import Path

import pytest

import office

FIXTURES = Path(__file__).parent / "fixtures"


def read(name: str) -> str:
    return office.text_of(name, (FIXTURES / name).read_bytes())


def test_a_word_file_keeps_its_paragraphs_and_tables():
    assert read("spec.docx") == ("Refund spec\nRefunds over 500 EUR need a second approval.\n"
                                 "Amount | Approver\n>500 | Finance lead")


def test_an_excel_file_is_read_sheet_by_sheet_with_its_columns_in_place():
    assert read("limits.xlsx") == ("## Sheet: Limits\nCountry\tMax refund\nHR\t500\nDE\t750.5\n\t\t\tnote\n\n"
                                   "## Sheet: Owners\nTeam\tOwner\nPayments\tAna")


def test_a_powerpoint_file_is_read_slide_by_slide():
    assert read("deck.pptx") == "## Slide 1\nRefund flow\nStep 1: request\nStep 2: approve"


def test_other_files_are_not_office_files_and_broken_ones_say_so():
    assert office.text_of("notes.pdf", b"%PDF") is None
    with pytest.raises(office.OfficeError, match="bad.xlsx could not be read"):
        office.text_of("bad.xlsx", b"not a zip")
