
from __future__ import annotations

import concurrent.futures
from collections import Counter
import copy
import hashlib
import logging
import math
import re
import threading
import time
import uuid
from urllib.parse import parse_qs, urlparse

from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from typing import Any

import httpx
from fastapi import HTTPException
from sqlalchemy import delete, desc, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy import update as sqla_update
from sqlalchemy.orm import Session, joinedload, load_only, object_session, undefer
from sqlalchemy.orm.exc import UnmappedInstanceError

from app.services.jobs import link_read
from app.services.matching.job_fit import extract_signal_text
from app.services.resumes import resume_shape
from app.services.runs import work_queue
from app.services.jobs.job_identity import canonical_job_url as _canonical_job_url
from app.services.runs.schedule_timing import wake_scheduler
from app.db import SessionLocal
from app.models.tables import AgentRun, Application, JobPosting, User
# Keep old import paths stable; risk policy and note updates live in resume_risks.
from app.services.resumes.resume_risks import (
    detect_resume_risks,
    merge_resume_risks,
    resume_risk_notes_text,
    save_resume_risk_note,
    unexplained_resume_risks,
)
from app.services.resumes.tailoring.rendering import layout_policy
from app.services.resumes.tailoring.rendering.layout_fit import page_verdict

from app.services.llm_config import call_json, merged_llm_config

logger = logging.getLogger(__name__)

from app.services.profile.career_profile import _job_fit_fp, _score_sort_key, parse_resume, serialize_profile

#: Keys the job-search API occupied in a USER's config, back when a user could
#: point the app at their own JobSpy service. STRIPPED, NOT READ: this service
#: has no code left that could fetch from an endpoint, so the only thing a
#: surviving key in an old `UserSettings.llm_config` row can do is travel into
#: an LLM config dict and look like a live capability to whoever reads it next.


from app.services.applications.tailoring import (get_recent_applications, JobLinkUnreadable, _active_tailoring_run, _job_description_source, _job_fit_verdict, _job_semantic_match, _job_source_info, _promote_interested_application_after_tailor, _read_the_page, hydrate_agent_result, select_job, serialize_job, start_agent_tailoring_for_job, start_tailoring_for_job, start_tailoring_for_jobs, start_tailoring_for_link, start_tailoring_for_manual_jd)


VISIBLE_JOBS_LIMIT = 500

# One rung of slack. A "senior" posting for someone who said "mid-to-senior" is
# not a mismatch, and penalising it would be worse than the problem.

#: STAGE 4. Three terms plus a penalty, all 0-1 and pool-relative, with the
#: dense channel taking the remainder. Measured over ten hand-labelled profiles
#: against 10,000 North American postings, aptness judged by title patterns
#: written independently of everything scored here.
#:
#:     shipped title=.25, level=.15, dense=.60       79.4%   recall@80 of ceiling
#:     title=.10, level=.05, dense=.85               83.8%   <- this
#:
#: THE OCCUPATION TAXONOMY IS GONE, and dropping it is why this works.
#: `role_shape.family` sorts the whole labour market into ~45 buckets, so it
#: cannot tell a registered nurse from a licensed practical nurse (both
#: `healthcare`) or a software engineer from a mechanical one (both
#: `engineering`) -- and those near neighbours are where essentially every
#: ranking error lives. Weighting it harder made things worse, not better: at a
#: 0.48 weight the nurse profile fell to 41%, because a coarse axis with a large
#: weight also buries the text signal that separates those jobs.
#:
#: The user's OWN confirmed target titles do the same job better and for free.
#: The lower structural weights also improved a separate ten-profile set from
#: 95.3% to 96.1% of its attainable top-80 ceiling, so the gain is not confined
#: to the ten profiles used for the sweep.
#:
#: OCCUPATION ITSELF IS NOT OPTIONAL. Removing it altogether, keeping only level
#: and clearance, scores 54.1% -- worse than dense alone. The finding is that
#: the taxonomy is the wrong instrument, not that the signal is unnecessary.

#: Stated level: `required_years` and `title_seniority`. The software-engineer
#: profile is carried almost entirely by this and the clearance penalty --
#: 31/80 on cosine alone, 78/80 with them -- while the nurse barely moves.
#: Different professions fail for different reasons, which is why no single
#: lever has ever served all of them.

#: Rungs of `role_shape` seniority tolerated either side of the user's own.

#: How much of the candidate pool gets an exact cosine re-score.
#:
#: THIS WAS 400, AND IT WAS THE REAL RETRIEVAL DEPTH — not the shortlist, and
#: not the pool. A posting outside this slice has no entry in `ideal_scores`, so
#: the loop below falls to `0.28 * fused_scores.get(id, 0.0)`. And `fused_scores`
#: is RRF over rankings BUILT FROM the re-scored ids, so a posting outside the
#: slice is not in it either: the `.get` returns 0.0 and the posting scores
#: EXACTLY ZERO. The comment used to call that "a much weaker ordering". It is
#: not an ordering at all.
#:
#: Measured on the two live accounts' stored rankings: 2,322 of 2,759 entries —
#: 84.2% — carry a score of exactly 0. Every one of them was retrieved, passed
#: the filters, and was then made permanently invisible, because the score floor
#: is 50 and nothing scored 0 can clear it. A user told "searching 12,880
#: postings that match your filters" was being ranked against about 437.
#:
#: THE POOL WAS ALWAYS SMALL ENOUGH TO SCORE WHOLE. `candidate_limit` is capped
#: at `match_cache.MATCH_POOL_CEILING` (1,000) per ANN pass and there are four
#: passes, so the deduped pool cannot exceed this number and in practice runs
#: 1,000-2,000. Timed against production, an exact four-target re-score costs
#: ~0.5-0.8 ms per posting FROM A LAPTOP, most of which is result transfer over
#: the open internet; the app runs beside the database. 400 was not buying
#: latency, it was discarding the pool.

#: HOW MANY JOB DESCRIPTIONS ONE BUILD MAY READ. A BUDGET, NOT A DEPTH.
#:
#: This used to be `CORPUS_RERANK_DEPTH`, and it selected the pool as
#: `scored_hits[:80]` — the top eighty by retrieval score, whether or not those
#: eighty had already been read. Verdicts are reused whenever the profile text is
#: unchanged, so on a repeat press almost every one of them was already known and
#: the reranker was handed nothing to do.
#:
#: Measured on production 2026-08-28. User 104's rebuild made ONE reranker
#: call — three postings, 2,488 input tokens — against a stored ranking of 2,329
#: entries of which 72 carried a verdict. 95.5% of a pool that had already been
#: retrieved, filtered, scored and sorted had never been read, and never would
#: be: the top eighty is stable, so the same eighty came back every day. A user
#: who applies daily exhausts the judged head in a week and the button then
#: returns yesterday's list.
#:
#: So the budget counts DESCRIPTIONS ACTUALLY READ. Postings with a reusable
#: verdict join the pool for free — they still order the head, they just do not
#: consume budget — and the reader walks further down the ranking until it has
#: found this many it has never seen. Cost per press is unchanged; what changes
#: is that the money buys something new each time.
#:
#: RAISED 80 -> 150 ON 2026-09-14, and this is the one number in the ranking
#: with a direct measurement behind it. Evaluated against user 104's own
#: decisions — 120 saved postings, 203 rejected — over the live corpus, with
#: production's own ranking and the reranker off:
#:
#:      depth   saved found   precision (of labelled)
#:         80        19              0.380
#:        150        32              0.410   <- here
#:        200        35              0.385
#:        250        36              0.375
#:
#: Reading to 150 finds 68% more of the postings this user actually saved AND
#: the precision among labelled postings RISES rather than decaying, so the
#: extra reads are not being spent on worse material — the head of the ranking
#: simply was not where all their keepers sat. Past 200 the curve is flat:
#: 200 -> 250 buys one more save for fifty descriptions.
#:
#: WHAT THIS DOES NOT FIX, so the next person does not read the gain as more
#: than it is: only 39 of that user's 87 still-retrievable saved postings were
#: in the retrieved pool AT ALL, and raising the pool ceiling twelvefold moved
#: that to 43 while COSTING top-80 quality. Depth is the cheap half of the
#: problem. The expensive half is a query that cannot separate the keepers
#: from the rejections in the first place.

#: How far down the ranking the walk may go looking for unread postings.
#:
#: EQUAL TO `EXACT_RESCORE_DEPTH` ON PURPOSE, and that is still the whole
#: justification: reading a job description costs the same wherever it sits, so
#: the budget should be spent where the ordering that chose it can be trusted.
#:
#: What changed is how much that is. `EXACT_RESCORE_DEPTH` now covers the entire
#: pool rather than its first 400, so the trustworthy region is the whole
#: ranking and the walk may look anywhere in it for something unread. That is
#: the point: the complaint this budget exists for is "the same eighty came back
#: every day", and a walk that stopped at 400 could only ever re-offer the head.

#: How much of the budget is held back for postings the corpus has acquired
#: since this user's last build (see the `fresh` pass in
#: `compute_corpus_matches`).
#:
#: WITHOUT A RESERVE, A NEW POSTING HAS TO BEAT THE STANDING CORPUS TO BE READ.
#: Measured for the two live accounts, both Toronto: ~227 postings arrive in
#: range each day against a standing shortlist of ~12,880. Competing purely on
#: cosine, a day's arrivals win a proportional handful of eighty slots, and the
#: deep walk above then spends the rest of the budget on the oldest part of the
#: ranking. A reserve makes the audition guaranteed rather than statistical,
#: which is the difference the daily user actually feels.
#: A CAP ON PRIORITY, NOT A HOLD-BACK. `_select_rerank_pool` fills fresh
#: postings first up to this many, then fills the REST of the budget from the
#: standing ranking. A day with no new postings therefore spends all 80 slots
#: on the standing ranking; nothing is ever left unread to protect the reserve.

#: The opt-in live lane's own read allowance, taken BEFORE the fresh reserve.
#:
#: The lane is the reason an opted-in account pressed the button, so its
#: candidates must be judged rather than left to win a slot on the audition
#: score — measured on the first live account, the arbitrary admission let six
#: of 39 eligible candidates be read and the rest were never scored at all.
#: Taken first, and bounded by the same budget, so at most this many of the
#: press's reads go to the lane and the standing ranking gets the remainder.
#: Deliberately equal to the fresh reserve: the lane's candidates ARE the
#: freshest arrivals, and a day with no live results spends these reads on the
#: standing ranking exactly as before.

#: How far back "new to this user" reaches when their last build is older than
#: that — or, on a first build, at all. A cap rather than an unbounded window:
#: past a fortnight a posting is not news, and the fresh pass would simply be a
#: second copy of the main one.

#: The most sibling postings one page will draw across all its banners.
#:
#: A CEILING ON THE STATEMENT, NOT ON THE TRUTH. `group_size` on the entry is
#: the real count and the card prints that; this bounds only how many of them
#: the page names a location for. A page of twenty rows could otherwise ask for
#: every live member of twenty groups, and one live group has 3,104 of them.

"""Superseding is a GATE ON THE WRITES, not an exception.

The first version of this raised from inside the publish callback, and it did
not work: the reranker swallowed everything its `on_progress` raised, on purpose
and correctly — publishing a partial result must never cost the run the complete
one it is on its way to producing. So a superseded build logged a traceback per
batch, carried on reranking, and then overwrote the wanted ranking with its own
at the end. Observed in production: a list appeared at 3.3 s, filled in to thirty
reranked rows by 19 s, and was replaced at 22 s by an empty page saying
"building".

So the check is asked at each of the three places that WRITE — the streaming
publish, the final save, and the expansion pass — plus once before the reranker
runs, which is where the money is. Nothing has to propagate anywhere.
"""

#: How many retrieval warm-ups may be in flight at once on one process.
#: Low on purpose: each is a full ANN scan, and the whole value of the thing is
#: that the pages it touches are shared — a machine already running two has a
#: warm cache and a third buys almost nothing.

#: In-flight count, tracked here rather than inferred from the pool.
#: `ThreadPoolExecutor` has an UNBOUNDED work queue and no option to bound it,
#: so `max_workers` caps how many run at once and not how many are accepted —
#: submit a thousand and a thousand are queued. Since the requirement is to
#: DROP the excess rather than delay it, the count has to be ours.

"""Bump when a change requires retiring every stored match set.

The September 14 local corrections deliberately retain this version: they
take effect on the next natural build, while hard filters apply on every read.
Forcing a rebuild of every account would spend new model calls. Verdict keys,
embedding versions and the read budget are unchanged.

7 (2026-09-09): the final register now orders every entry by its match label,
not only the promoted head. Apply entries lead, then maybe, unscored and skip;
the established promoted-first, score-within-slice order breaks ties.

6 (2026-08-31): stage 4 drops the occupation taxonomy. Ordering is the dense
channel corrected by the user's own target titles, stated level, and a clearance
penalty; `role_shape.family` no longer enters the score. Measured 77.4% -> 81.7%
recall@80 over ten profiles, and 78.0% -> 83.9% on the five held out from
tuning.

5 (2026-08-31): stage 4 corrects a dense ordering with two small structural
axes instead of summing incompatible scales. Every term is now 0-1 and
pool-relative instead of a weighted sum over a cosine, an RRF score and two
flat 12-point penalties; `required_years` and `title_seniority` enter the
ordering for the first time; the occupation floor no longer vetoes an on-target
posting. Ordering changes, the score DISTRIBUTION does not.

4 (2026-08-31): the exact re-score covers the whole pool. 84.2% of stored
entries scored exactly 0 because they fell outside a 400-deep slice, which put
them under the score floor and out of the product entirely.

3 (2026-08-31): an unplaceable title stopped being free. The family penalty
only ever fired on titles that place, so the top eighty filled with the ones
that do not — measured at 100% and 57.5% of the two live accounts' rerank
pools. Unknown now costs the measured base rate.

2 (2026-08-31): `role_shape._FAMILY` went from 21 families to 41. The math did
not move, but its INPUT did: `shape_penalty` skips a title it cannot place, so
every newly-placed family is a posting that now takes the 12-point family
penalty and did not before — and `wanted_families` changes on the user's side
for the same reason. Recruiting, information security, laboratory work, the
creative trades and a dozen more were invisible to the penalty entirely.

A stored ranking is only reused when `match_set_fingerprint` still matches, and
that hash covers the ranking's *inputs* — the ideal role, the filters, the corpus
version. It says nothing about the code that consumed them. So a change to how a
score is computed leaves every existing `user_match_sets` row looking perfectly
valid, and a correct fingerprint keeps a WRONG ranking alive forever: the user
sees the old order until something unrelated to the fix happens to invalidate it.

Bump this in the same commit as any change to the blend, the fusion weights, the
penalties, or the learned terms. One integer is the whole escape hatch.
"""

#: "the caller did not resolve this", distinct from "the caller resolved it and
#: the user has no such row" — which is a real and common state that None means.

# REMOVED 2026-08-29: the engagement-affinity term, and the learned
# reject-title channel that was built beside it.
#
# Both scored a posting by cosine against something derived from the user's own
# saves and rejections, and both were measured on live decisions rather than
# argued about:
#
#   * the positive/negative centroids sit at cosine 0.955-0.959 — inside a list
#     already filtered to one person's field, what they keep and what they bin
#     are nearly the same point — and weighting their difference made ranking
#     monotonically WORSE at every weight tried (concordance 0.533 at w=0 down
#     to 0.427 at w=4, rejects-in-top-10 rising 4 -> 6);
#   * the learned reject-title vector had the same defect one layer up. After
#     excluding titles the user also SAVED, what remained of one user's reject
#     document was "Service Coordinator, Inventory Coordinator, Studio
#     Coordinator, Workplace Experience Coordinator" — the same neighbourhood as
#     the "Operations Coordinator, Logistics Coordinator" they keep. Subtracting
#     it would have pulled down the saves.
#
# The reason is structural and not a tuning problem: a rejection is one clause
# inside a posting that otherwise matches, and any cosine averages the whole
# document into a single number, which is precisely the operation that destroys
# a one-clause veto. "Operations Coordinator" appears in BOTH piles for one real
# user, so no similarity score of any kind can separate them.
#
# REMOVED 2026-09-23: the clause-level reader that replaced it
# (`app/services/preference_synthesis.py`) went out with the LLM reranker it fed.
# A rejection now only excludes that one posting from retrieval — see
# `posting_signals.rejected_ids` — and nothing ranks against the rejected pile.

_COUNTRY_ALIASES: dict[str, tuple[str, ...]] = {
    "canada": ("canada", "canadian"),
    "united states": ("united states of america", "united states", "u.s.a.", "u.s.a", "usa", "u.s.", "us"),
    "united kingdom": ("united kingdom", "great britain", "u.k.", "uk"),
    "australia": ("australia", "australian"),
    "new zealand": ("new zealand",),
    "india": ("india", "indian"),
    "germany": ("germany",),
    "france": ("france",),
    "ireland": ("ireland",),
    "netherlands": ("netherlands",),
}
for _country_name in (
    "afghanistan", "albania", "algeria", "andorra", "angola", "antigua and barbuda",
    "argentina", "armenia", "austria", "azerbaijan", "bahamas", "bahrain", "bangladesh",
    "barbados", "belarus", "belgium", "belize", "benin", "bhutan", "bolivia",
    "bosnia and herzegovina", "botswana", "brazil", "brunei", "bulgaria", "burkina faso",
    "burundi", "cabo verde", "cambodia", "cameroon", "central african republic", "chad",
    "chile", "china", "colombia", "comoros", "costa rica", "croatia", "cuba", "cyprus",
    "czechia", "democratic republic of the congo", "denmark", "djibouti", "dominica",
    "dominican republic", "ecuador", "egypt", "el salvador", "equatorial guinea", "eritrea",
    "estonia", "eswatini", "ethiopia", "fiji", "finland", "gabon", "gambia", "georgia",
    "ghana", "greece", "grenada", "guatemala", "guinea", "guinea bissau", "guyana",
    "haiti", "honduras", "hungary", "iceland", "indonesia", "iran", "iraq", "israel",
    "italy", "ivory coast", "jamaica", "japan", "jordan", "kazakhstan", "kenya",
    "kiribati", "kuwait", "kyrgyzstan", "laos", "latvia", "lebanon", "lesotho", "liberia",
    "libya", "liechtenstein", "lithuania", "luxembourg", "madagascar", "malawi", "malaysia",
    "maldives", "mali", "malta", "marshall islands", "mauritania", "mauritius", "mexico",
    "micronesia", "moldova", "monaco", "mongolia", "montenegro", "morocco", "mozambique",
    "myanmar", "namibia", "nauru", "nepal", "nicaragua", "niger", "nigeria", "north korea",
    "north macedonia", "norway", "oman", "pakistan", "palau", "palestine", "panama",
    "papua new guinea", "paraguay", "peru", "philippines", "poland", "portugal",
    "qatar", "republic of the congo", "romania", "russia", "rwanda", "saint kitts and nevis",
    "saint lucia", "saint vincent and the grenadines", "samoa", "san marino",
    "sao tome and principe", "saudi arabia", "senegal", "serbia", "seychelles",
    "sierra leone", "singapore", "slovakia", "slovenia", "solomon islands", "somalia",
    "south africa", "south korea", "south sudan", "spain", "sri lanka", "sudan", "suriname",
    "sweden", "switzerland", "syria", "taiwan", "tajikistan", "tanzania", "thailand",
    "timor leste", "togo", "tonga", "trinidad and tobago", "tunisia", "turkey",
    "turkmenistan", "tuvalu", "uganda", "ukraine", "united arab emirates", "uruguay",
    "uzbekistan", "vanuatu", "vatican city", "venezuela", "vietnam", "yemen", "zambia",
    "zimbabwe",
):
    _COUNTRY_ALIASES.setdefault(_country_name, (_country_name,))

#: Every stage an application can be in.
#:
#: `submission_failed` is set by the AGENT API when an assistant tried to file an
#: application and could not — a sign-in wall, a captcha, an email confirmation
#: nobody has clicked. It has to be in this set or the status writer below
#: silently rewrites it to `interested` on the next manual change, which would
#: turn "attempted and blocked" into "not started" without telling anyone.

#: The two learning passes below had no `AgentRun` at all — they were
#: fire-and-forget threads with an in-process set as their only guard against
#: running twice for one user. That guard was already wrong on two machines and
#: is meaningless on ten. A queued row is the guard now, enforced by the
#: database, and it comes with a retry and a record of what happened.

# `run_tailoring_in_background` AND `run_tailoring_batch_in_background` WERE
# HERE, and they are gone rather than merely unused.
#
# Both took an already-created run and executed the pipeline right there, and
# both were scheduled through FastAPI's `BackgroundTasks`. That is the shape
# the work queue exists to remove: a sync background task draws on anyio's
# thread limiter — the SAME one every route in this app draws from, because
# every route here is a sync `def` — so a handful of concurrent multi-minute
# tailoring runs could stall a whole web process while the machine looked idle.
#
# A run row is a work order now, and app/worker.py executes it
# (services/run_dispatch._run_tailoring is where the body went). Leaving a
# convenience helper here that means "run this multi-minute pipeline in the
# current thread" would be an invitation to reintroduce exactly that.
#
# The two guarantees they carried are both kept, in better places:
#
#   ORDER WITHIN A BATCH — was a for-loop inside one task, so it held only
#   within that thread. It is now `work_queue.claim`'s fairness clause, which
#   refuses a run whose user already has one running ANYWHERE in the fleet, so
#   job 2 cannot start before job 1 no matter which worker takes it. It also
#   stops one person's batch of twenty occupying every worker.
#   (tests/test_work_queue.py::test_a_batch_for_one_user_runs_strictly_in_order)
#
#   A FAILURE DOES NOT STOP THE REST — was the try/except inside the loop.
#   Runs are independent rows now, and a failure releases one run without
#   touching any other.
#   (tests/test_worker_loop.py::test_a_raising_handler_requeues_rather_than_losing_the_run)

#: How recently a search must have run for a sign-in to skip starting another.
#:
#: SIGN-IN IS UNBOUNDED AND A SEARCH IS NOT CHEAP. One run is up to
#: `MAX_SEARCH_FIT_CHECKS` (60) fit-check calls plus a full rerank of the
#: corpus ranking — and there is no per-user rate limit anywhere else in the
#: app, so "search on every sign-in" taken literally means a user who signs in
#: ten times a day pays for ten searches. That is not what anyone wants from
#: the feature; what they want is for results to already be there.
#:
#: Six hours delivers that. Sign in after a night and a search starts before
#: you have finished reading the page; sign in again twenty minutes later and
#: nothing happens, because the answer is already fresh. The Jobs page button
#: is unaffected — an explicit request is always honoured.

#: How long a warm search waits for an in-flight ranking build to finish.
#:
#: Not a politeness. The machine is `shared-cpu-1x` with one vCPU, and a search
#: opens by running `store_corpus_matches` — the same pipeline a match build is
#: already running. Starting both at once makes the FIRST LIST slower, which is
#: the number this whole path exists to protect; the search's own results are
#: minutes away either way and lose nothing by starting a few seconds later.

# tailor_resume_tool WAS HERE: an in-app chat-agent tool that started tailoring
# on SwiftFit's own model API. It was never registered in CAREER_TOOLS, and it
# was deleted when agent tailoring became agent-executed only (the MCP
# start_agent_tailoring tools). Tailoring in the app is the Tailor button.

# ---------------------------------------------------------------- resume edits
# Entries are addressed by the `id` show_resume returns, never by position.
# Position is what the model can miscount, and an off-by-one here edits the
# wrong job rather than failing — the kind of mistake nobody notices until a
# tailored resume goes out with the wrong employer on it.
