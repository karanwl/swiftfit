"""The one place that decides whether a model's resume JSON is usable.

WHY THIS EXISTS SEPARATELY FROM `normalize_resume_for_latex`. The normalizer is
deliberately forgiving — it reads a dozen key aliases and shrugs at missing
sections, because a slightly-off model response should still render. That
leniency is exactly what makes it a bad gate: hand it `{"resume": "a string"}`
and it returns a resume with no name, no roles, and no error, and the run ships
a blank page.

Once a user can supply their OWN tailoring prompt, that stops being a rare model
flake and becomes an ordinary consequence of a prompt that forgot to restate the
schema. So the writer's output is checked against the contract before anything
downstream sees it, and the repair ladder is: ask the model to reshape it, then
coerce deterministically, then fail with a message that names the cause.
"""

from __future__ import annotations

from typing import Any

#: Sections the contract names. Kept beside `FINAL_RESUME_SCHEMA` in
#: `prompts.py` — a section added there must be added here or it is neither
#: validated nor coerced.
_LIST_SECTIONS = ("contact", "experience", "education", "certifications", "extra_sections", "section_order")

#: Where a model puts the resume body when it ignores the `resume` wrapper.
#: Any one of these at the top level means "this IS the resume object".
_BARE_RESUME_KEYS = ("name", "summary", "experience", "education", "skills")


def resume_object(payload: Any) -> dict[str, Any] | None:
    """The resume body, wherever the model put it, or None if there isn't one."""

    if not isinstance(payload, dict):
        return None
    inner = payload.get("resume")
    if isinstance(inner, dict):
        return inner
    if any(key in payload for key in _BARE_RESUME_KEYS):
        return payload
    return None


def _type_name(value: Any) -> str:

    name = {dict: "object", list: "array", str: "string", int: "number", float: "number", bool: "boolean"}.get(
        type(value), "null" if value is None else type(value).__name__
    )
    return f"an {name}" if name[0] in "aeiou" else f"a {name}"


def _entry_count(value: Any) -> int:
    """How many entries a section actually holds.

    Truthiness does not answer this. `{"section_title": "Projects", "items": []}`
    is a truthy dict and an empty section, and reading it as content is how an
    empty page passes a content check.
    """

    if isinstance(value, list):
        return len(value)
    if isinstance(value, dict):
        return len(value.get("items") or value.get("groups") or [])
    return 1 if value else 0


def _as_object_list(value: Any) -> list[dict[str, Any]]:
    """A list of objects out of whatever arrived where one was contracted.

    A SINGLE OBJECT IS THE COMMON MISS, not a missing section: a model with one
    role to report writes `"experience": {...}` about as often as it writes the
    one-element array. Dropping it loses the only job on the page, so it is
    wrapped rather than discarded.
    """

    if isinstance(value, dict):
        return [value]
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    return []


def validate_final_resume(payload: Any) -> list[str]:
    """Every way this payload breaks the final-resume contract, in plain words.

    The list is fed back to the model verbatim on the repair pass, so each entry
    names the path and what was found rather than quoting a schema fragment — a
    model handed "expected array" re-emits the same shape, and a model handed
    "`resume.experience` is a string, not an array of roles" fixes it.
    """

    if not isinstance(payload, dict):
        return [f"The response is {_type_name(payload)}, not a JSON object."]

    source = resume_object(payload)
    if source is None:
        return ["The response has no `resume` object. Every visible section must live under a top-level `resume` key."]

    problems: list[str] = []

    if not isinstance(source.get("name"), str) or not source.get("name", "").strip():
        problems.append("`resume.name` is missing or empty. It must be the candidate's name as a string.")

    if not isinstance(source.get("summary", ""), str):
        problems.append(f"`resume.summary` is {_type_name(source.get('summary'))}, not a string.")

    for key in _LIST_SECTIONS:
        value = source.get(key)
        if value is not None and not isinstance(value, list):
            problems.append(f"`resume.{key}` is {_type_name(value)}, not an array.")

    experience = source.get("experience")
    if isinstance(experience, list):
        for index, role in enumerate(experience, start=1):
            if not isinstance(role, dict):
                problems.append(f"`resume.experience[{index}]` is {_type_name(role)}, not an object.")
                continue
            bullets = role.get("bullets")
            if bullets is not None and not isinstance(bullets, list):
                problems.append(
                    f"`resume.experience[{index}].bullets` is {_type_name(bullets)}, not an array of strings."
                )

    # THE FATAL CONDITION IS AN EMPTY PAGE, NOT AN EMPTY SECTION, and an earlier
    # draft of this guard got that wrong: it required a non-empty `experience`,
    # which is right for almost every resume and wrong for the one case that
    # most needs the product — a new graduate or career changer whose whole
    # case is projects and education. That resume renders. Refusing it would
    # have been a terminal failure on a document the app handles fine.
    if not any(_entry_count(source.get(key)) for key in ("experience", "projects", "education", "extra_sections", "certifications")):
        problems.append(
            "The resume has no content in any section — no experience, projects, education or certifications. "
            "At least one section must carry entries."
        )

    skills = source.get("skills")
    if skills is not None and not isinstance(skills, (dict, list)):
        problems.append(f"`resume.skills` is {_type_name(skills)}, not an object with a `groups` array.")
    elif isinstance(skills, dict):
        groups = skills.get("groups")
        if groups is not None and not isinstance(groups, list):
            problems.append(f"`resume.skills.groups` is {_type_name(groups)}, not an array of groups.")

    projects = source.get("projects")
    if projects is not None and not isinstance(projects, (dict, list)):
        problems.append(f"`resume.projects` is {_type_name(projects)}, not an object with an `items` array.")

    return problems


def _split_bullet_lines(value: str) -> list[str]:
    """Split a bullet blob on line breaks, stripping each line's markers.

    A model that returns one bullet as "first\nsecond" meant two bullets.
    Leaving the newline in reaches the PDF as an unprintable U+000A and costs
    the run its page measurement; folding it to a space would weld two
    sentences into one. Splitting is the lossless reading.
    """
    return [line.strip(" \t-•*") for line in value.splitlines() if line.strip()]


def _as_string_list(value: Any) -> list[str]:

    if value is None:
        return []
    if isinstance(value, str):
        # A MODEL THAT RETURNS ONE STRING USUALLY RETURNED SEVERAL. Bullets
        # written as one newline-joined blob are the single most common shape
        # error, and splitting them is lossless where wrapping them is not.
        parts = _split_bullet_lines(value)
        return parts or ([value.strip()] if value.strip() else [])
    if isinstance(value, list):
        out: list[str] = []
        for item in value:
            if isinstance(item, str):
                out.extend(_split_bullet_lines(item))
            elif isinstance(item, dict):
                text = item.get("text") or item.get("bullet") or item.get("item") or item.get("description")
                if isinstance(text, str):
                    out.extend(_split_bullet_lines(text))
        return out
    return []


def coerce_final_resume(payload: Any) -> dict[str, Any]:
    """Force whatever came back into the contract, losing as little as possible.

    Deterministic last resort, reached only after the model has been asked once
    to reshape its own output. It never invents content; it moves and retypes
    what is there. Anything it cannot place is dropped, and `validate_final_resume`
    on the result is what decides whether the run may continue.
    """

    if not isinstance(payload, dict):
        return {"resume": {}}

    source = resume_object(payload) or {}
    result = dict(source)

    name = source.get("name") or source.get("candidate_name") or source.get("full_name")
    result["name"] = name.strip() if isinstance(name, str) else ""

    summary = source.get("summary") or source.get("professional_summary")
    result["summary"] = summary.strip() if isinstance(summary, str) else ""

    contact = source.get("contact")
    if isinstance(contact, dict):
        result["contact"] = contact
    else:
        result["contact"] = _as_string_list(contact)

    roles: list[dict[str, Any]] = []
    for role in _as_object_list(source.get("experience")):
        roles.append({
            "title": str(role.get("title") or role.get("role") or "").strip(),
            "company": str(role.get("company") or role.get("employer") or "").strip(),
            "location": str(role.get("location") or "").strip(),
            "dates": str(role.get("dates") or role.get("date") or role.get("period") or "").strip(),
            "bullets": _as_string_list(role.get("bullets") or role.get("highlights") or role.get("items")),
        })
    result["experience"] = roles

    skills = source.get("skills")
    if isinstance(skills, dict):
        groups = [
            {
                "title": str(group.get("title") or group.get("label") or group.get("category") or "").strip(),
                "items": _as_string_list(group.get("items") or group.get("skills")),
            }
            for group in (skills.get("groups") if isinstance(skills.get("groups"), list) else [])
            if isinstance(group, dict)
        ]
        result["skills"] = {
            "section_title": str(skills.get("section_title") or "Technical Skills"),
            "groups": [group for group in groups if group["items"]],
        }
    elif isinstance(skills, list):
        # A FLAT LIST IS A SINGLE UNTITLED GROUP, not a malformed one. The
        # normalizer already reads this shape; keeping it here means a coerced
        # payload and an uncoerced one print the same section.
        flat = _as_string_list(skills)
        result["skills"] = {"section_title": "Technical Skills", "groups": [{"title": "", "items": flat}] if flat else []}
    elif skills is not None:
        result["skills"] = {"section_title": "Technical Skills", "groups": []}

    projects = source.get("projects")
    if isinstance(projects, dict) and not isinstance(projects.get("items"), list):
        # An object that is a project rather than a project SECTION — it has a
        # name and bullets where the contract expects `section_title`/`items`.
        if projects.get("name") or projects.get("title"):
            result["projects"] = {"section_title": "Projects", "items": [projects]}
    elif projects is not None and not isinstance(projects, dict):
        result["projects"] = {"section_title": "Projects", "items": _as_object_list(projects)}

    for key in ("education", "extra_sections"):
        if source.get(key) is not None:
            result[key] = _as_object_list(source.get(key))
    if source.get("certifications") is not None:
        certs = source["certifications"]
        # Certificates are contracted as strings but arrive as objects often
        # enough that `certification_text` in the renderer exists for it; keep
        # both shapes rather than flattening away the issuer and the date.
        result["certifications"] = certs if isinstance(certs, list) else _as_string_list(certs)
    if source.get("section_order") is not None:
        result["section_order"] = _as_string_list(source["section_order"])

    out: dict[str, Any] = {"resume": result}
    if isinstance(payload.get("positioning"), dict):
        out["positioning"] = payload["positioning"]
    return out
