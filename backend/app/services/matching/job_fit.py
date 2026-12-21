

from __future__ import annotations

import math
import re
from collections import Counter


_WORD_RE = re.compile(r"[a-zA-Z][a-zA-Z\-]{2,}")


def extract_signal_text(description: str, max_chars: int = 2000) -> str:
    """The JD a model should read, at most `max_chars`.

    Section-aware boilerplate removal (`jd_sections`), THEN the length cap - so
    a long posting's requirements are no longer cut off to make room for its
    benefits and EEO text. Measured on 194 held-out labelled postings: 29.7%
    of boilerplate characters kept against 49.2% for the old keyword filter,
    with less role text lost (1.4% vs 1.7%).
    """
    from app.services.jobs.jd_sections import clean_for_llm

    return clean_for_llm(description)[:max_chars]


