"""What a downloaded resume is called.

Twenty applications produce twenty files in one downloads folder, and
"resume (7).pdf" identifies none of them. Every case below is a real employer
name shape rather than a made-up one, because the whole value of the rule is
that the company stays recognisable.
"""
from __future__ import annotations

import pytest

from app.services.resumes.tailoring.rendering.filenames import content_disposition, resume_download_name, short_company


@pytest.mark.parametrize("name,company,expected", [
    # The ordinary case: a short employer name survives whole.
    ("Sam Rivera", "CMiC", "Resume_Sam_CMiC.pdf"),
    ("Ben Aturu", "EllisDon", "Resume_Ben_EllisDon.pdf"),
    ("Margaret Chen", "Metro Supply Chain", "Resume_Margaret_MetroSupplyChain.pdf"),
    # Too long joined, so the initials carry it - and they stay recognisable,
    # which a truncation ("ComputerMethodsInte") would not.
    ("Sam Rivera", "Computer Methods International Corp", "Resume_Sam_CMI.pdf"),
    ("Rosa Delgado", "Scarborough Health Network", "Resume_Rosa_SHN.pdf"),
    ("Nikhil Sharma", "Restaurant Brands International", "Resume_Nikhil_RBI.pdf"),
    # A legal suffix identifies nothing, so it never reaches the filename.
    ("Ada Byron", "Float Financial Inc.", "Resume_Ada_FloatFinancial.pdf"),
    ("Ada Byron", "Jobber Ltd", "Resume_Ada_Jobber.pdf"),
    # A dotted suffix has to close up before it can be recognised at all.
    ("Jose Alvarez", "Nestle S.A.", "Resume_Jose_Nestle.pdf"),
    # Skipped words are dropped from INITIALS, not from the written-out form:
    # "BankMontreal" names a company that does not exist.
    ("Priya Raman", "Bank of Montreal", "Resume_Priya_BankofMontreal.pdf"),
])
def test_the_company_stays_recognisable(name, company, expected):
    assert resume_download_name(name, company) == expected


@pytest.mark.parametrize("name,company,expected", [
    # Each part is optional and the stem never collapses to an underscore.
    ("Chloe Bennett", "", "Resume_Chloe.pdf"),          # base resume: no employer
    ("", "Jobber", "Resume_Jobber.pdf"),                # no parsed name
    ("", "", "Resume.pdf"),                             # neither
    ("   ", "   ", "Resume.pdf"),
])
def test_a_missing_part_is_left_out_rather_than_faked(name, company, expected):
    assert resume_download_name(name, company) == expected


def test_accents_fold_rather_than_vanish():
    assert resume_download_name("José Álvarez", "Peñoles") == "Resume_Jose_Penoles.pdf"


def test_a_name_with_no_ascii_form_degrades_to_the_rest():
    # Content-Disposition's `filename` must be ASCII. Folding a script that has
    # no ASCII form leaves nothing, and the honest answer is the parts that
    # survive - not a mangled stem and not a crash.
    assert resume_download_name("李明", "Shopify") == "Resume_Shopify.pdf"


@pytest.mark.parametrize("ext,expected", [
    ("pdf", "Resume_Sam_CMiC.pdf"), ("docx", "Resume_Sam_CMiC.docx"),
    ("txt", "Resume_Sam_CMiC.txt"), ("", "Resume_Sam_CMiC.pdf"),
    (".PDF", "Resume_Sam_CMiC.pdf"),
])
def test_the_extension_is_normalised(ext, expected):
    assert resume_download_name("Sam Rivera", "CMiC", ext) == expected


def test_nothing_reaches_the_header_that_could_break_it():
    # A quoted `filename` cannot contain a quote, a semicolon or a newline, and
    # a header built from user-supplied text is where that gets tested.
    header = content_disposition("attachment", 'Ka"ran; Maria\n', 'Ac"me; Corp\n', "pdf")
    # The quote is not a name character, so it splits the word and only "Ka"
    # survives - safe, and the point of the check is the four characters below.
    assert header == 'attachment; filename="Resume_Ka_Acme.pdf"'
    stem = header.split('filename="', 1)[1].rstrip('"')
    for bad in ('"', ";", "\n", "\r"):
        assert bad not in stem


@pytest.mark.parametrize("company", ["A", "&", "Inc.", "Ltd", "of the"])
def test_a_company_that_is_all_noise_is_dropped(company):
    # Stripping suffixes and skip-words can empty the name. That is a company
    # part with nothing in it, not a reason to emit "Resume_Sam_.pdf".
    assert resume_download_name("Sam Rivera", company).startswith("Resume_Sam")
    assert "__" not in resume_download_name("Sam Rivera", company)


@pytest.mark.parametrize("name,expected", [
    ("Siobhan O'Brien", "Resume_Siobhan.pdf"),
    ("O'Brien", "Resume_OBrien.pdf"),
    ("Renée D\u2019Angelo", "Resume_Renee.pdf"),
])
def test_an_apostrophe_does_not_cut_a_name_in_half(name, expected):
    # Splitting on it would offer "O" as this person's first name.
    assert resume_download_name(name) == expected


def test_a_two_letter_acronym_is_kept_but_a_one_letter_one_is_not():
    assert short_company("Scarborough Health Network Regional Authority") == "SHNRA"
    # One significant word that is simply long: initials would be a single
    # letter, so the word itself is the better label.
    assert short_company("Telecommunications") == "Telecommunications"
