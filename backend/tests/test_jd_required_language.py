

from __future__ import annotations

import os

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("AUTH_SECRET", "test-secret-not-a-real-one-1234567890")
os.environ.setdefault("FRONTEND_ORIGINS", "http://localhost:3000")

import pytest  # noqa: E402

from app.services.jobs.jd_extract import required_languages  # noqa: E402


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Fluent German required for this role.", ("german",)),
        ("Must have native fluency in Mandarin Chinese.", ("mandarin",)),
        ("Bilingual (English/Spanish) required.", ("spanish",)),
        ("Requires professional working proficiency in Japanese.", ("japanese",)),
        # A hard modifier at the end of an enumeration binds it, exactly as a
        # hedge there would. Both are real corpus phrasings.
        ("Bilingual proficiency in Japanese and English (written and verbal) required", ("japanese",)),
        ("Reading, writing and oral fluency in BOTH the Korean & English language", ("korean",)),
    ],
)
def test_a_stated_requirement_is_found(text, expected):
    assert required_languages(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        # Hedged inline: the preference modifier sits nearer than any
        # requirement one, which is the same test `_required_years` applies.
        "German is a plus.",
        "Fluent French would be an asset.",
        "Spanish-speaking candidates are encouraged to apply.",
        # FOUND IN THE LIVE CORPUS, and the single commonest way a
        # preference is phrased. The slash pairs the two languages;
        # treating it as a clause boundary (which is right for years,
        # "3 years SQL / 5 years Python") threw the hedge away and made
        # this read as a requirement. It was half of all false positives
        # across 400 trawled postings.
        "Familiarity with Repsly or Salesforce Bilingual (Spanish/English) is a plus Benefits",
        # ALSO FROM THE CORPUS. Languages are ENUMERATED and the hedge governs
        # the list from its end, which is the opposite of how a years bar is
        # written ("3 years SQL / 5 years Python" are separate bars). Splitting
        # the window on the comma or the slash hid every one of these.
        "Fluency in other European Languages (German, French, Spanish, Italian) or Arabic preferred",
        "Fluency on the following languages: Tagalog, Mandarin, German, French or Italian is an advantage",
        # Hedged by SECTION. A clause cannot see its own heading, so the
        # preferred block is removed wholesale before scanning.
        "Requirements:\n- 3 years of SQL\n\nPreferred Qualifications:\n- Fluent French\n",
    ],
)
def test_a_preference_is_not_a_requirement(text):
    assert required_languages(text) == ()


@pytest.mark.parametrize(
    "text",
    [
        # THE TRAP THIS EXTRACTOR EXISTS TO SURVIVE. Every one of these is a
        # programming language in a position a spoken language would occupy.
        "5+ years of Go and Rust experience required.",
        "Experience with R and Java is required.",
        "Must be proficient in Python, Ruby and Scala.",
        "Fluency in Swift and Kotlin required for this iOS role.",
        "Strong command of C and Perl required.",
    ],
)
def test_a_programming_language_is_never_a_spoken_language(text):
    assert required_languages(text) == ()


@pytest.mark.parametrize(
    "text",
    [
        # A language NAME with no proficiency phrase is prose, not a demand.
        "Our Berlin office serves the German market.",
        "You will support our French and Italian customers.",
        # Boilerplate that talks about language without naming one.
        "Excellent written and verbal communication skills.",
        "We welcome speakers of all languages.",
    ],
)
def test_prose_and_boilerplate_do_not_fire(text):
    assert required_languages(text) == ()


def test_english_is_never_returned():

    assert required_languages("Fluent English required.") == ()


def test_the_specific_name_wins_over_the_umbrella_one():

    assert required_languages("Fluent Chinese (Mandarin) required.") == ("mandarin",)


def test_two_requirements_both_come_back_sorted():
    assert required_languages(
        "Must be fluent in German. Fluency in Dutch is also required."
    ) == ("dutch", "german")


def test_an_empty_description_is_not_an_error():
    assert required_languages("") == ()
    assert required_languages(None or "") == ()


# ---------------------------------------------------------------------------
# The title states it, and the body never does
# ---------------------------------------------------------------------------
#
# Seven of the postings in the frozen decision fixture name their language in
# the title and nowhere else, and the extractor saw none of them. They are all
# one user's list, and that user rejected all seven.


@pytest.mark.parametrize(
    "title, expected",
    [
        ("Client Service Representative (Spanish)", ("spanish",)),
        ("Client Service Representative [Hourly]  (Portuguese)", ("portuguese",)),
        ("Client Service Representative (Mandarin/Cantonese)", ("cantonese", "mandarin")),
        ("Customer Service Representative Mandarin Speaking", ("mandarin",)),
        ("Personal Banking Associate-Mandarin Speaking", ("mandarin",)),
        ("Farsi Speaking CSR Required", ("farsi",)),
    ],
)
def test_a_language_named_in_the_title_is_a_requirement(title, expected):

    assert required_languages("Serve our clients at a downtown branch.", title) == expected


@pytest.mark.parametrize(
    "title",
    [
        # A territory is not a language bar, and a bare name in a title has no
        # clause around it to settle which one it is.
        "Analyst, Spanish Market",
        "Account Executive - German Region",
        "Software Engineer, Go",
    ],
)
def test_a_bare_name_in_a_title_is_not_a_requirement(title):
    assert required_languages("Build and ship our product.", title) == ()


def test_the_title_is_additive_not_a_replacement():

    assert required_languages("Fluent German required.", "Support Agent (Spanish)") == (
        "german",
        "spanish",
    )


def test_english_in_a_title_is_still_never_returned():
    assert required_languages("Serve our clients.", "Client Advisor (English)") == ()


# ---------------------------------------------------------------------------
# The clause is about how they hire, not about the job
# ---------------------------------------------------------------------------


def test_a_recruitment_process_sentence_is_not_a_requirement():

    assert required_languages(
        "We may ask you to complete an attribute-based assessment and other "
        "skills test (such as simulation, coding, French proficiency)."
    ) == ()


def test_the_process_sentence_does_not_suppress_a_real_requirement():

    assert required_languages(
        "Fluent French required for this role.\n"
        "We may ask you to complete a skills test (such as coding, "
        "Spanish proficiency)."
    ) == ("french",)


@pytest.mark.parametrize(
    "title",
    [
        # Bracketed, but the bracket is about something other than a language.
        "Analyst (Remote, Spanish Market)",
        "Client Advisor (Toronto - French Quarter branch)",
        "Engineer (Go, Rust)",
    ],
)
def test_a_bracket_holding_more_than_languages_is_not_a_requirement(title):
    assert required_languages("Build and ship our product.", title) == ()


def test_a_bracket_may_carry_the_words_that_keep_a_language_company():

    assert required_languages(
        "Serve our clients.", "Client Advisor (Mandarin & Cantonese speaking)"
    ) == ("cantonese", "mandarin")
