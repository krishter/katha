"""
What she meant by her answer to an ask (docs/specs/CONVERSATION_CARDS.md §9.3).

Four questions get a labelled answer: the offer to read a card ("shall I
read it to you?"), the read-back itself ("shall I send this to Priya?"),
the sharing question ("would you like me to share some of these with
Priya?"), and the consent question itself ("may I record our
conversations?", core/parent_consent.py, P3). Her reply can be in any
language, code-mixed, and is often not an answer at all.

The rule is core/parent_consent.py's: when in doubt, it is not a yes.
Getting this wrong in the permissive direction sends her words to her
child without her agreement, which is the one thing cards must never do.
So every failure, from a timeout to a label the model invents, lands on
the label that sends nothing, and a positive label stands only if the
words it relied on are really in what she said.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from adapters import llm
from adapters.llm import Message
from config import settings
from consolidation.pipeline import parse_json_object

logger = logging.getLogger(__name__)

OFFER = "offer"
READBACK = "readback"
SHARE = "share"
CONSENT = "consent"
# Katha could not write part of a story the way she told it: tell that
# part again, or set the story aside (STORIES.md §6c).
RETELL = "retell"
# Her child sent a question on something personal, and Katha asked, without
# saying what it is, whether she would like to hear it (STORIES.md §6c).
QUESTION_OFFER = "question_offer"
# Not an answer to a question: whether something she said mid-conversation
# asks Katha to stop for good (core/withdrawal.py, P4).
WITHDRAW = "withdraw"

LABELS: dict[str, tuple[str, ...]] = {
    OFFER: ("yes", "not_now", "other"),
    READBACK: ("approve", "correction", "keep_private", "not_now", "unclear"),
    SHARE: ("yes", "no", "unclear"),
    CONSENT: ("yes", "no", "unclear"),
    RETELL: ("retell", "set_aside", "not_now", "unclear"),
    QUESTION_OFFER: ("yes", "no", "not_now", "unclear"),
    WITHDRAW: ("withdraw", "pause", "none"),
}

# What each kind falls back to: the label that sends and changes nothing.
SAFE: dict[str, str] = {
    OFFER: "other",
    READBACK: "unclear",
    SHARE: "unclear",
    CONSENT: "unclear",
    RETELL: "unclear",
    QUESTION_OFFER: "unclear",
    WITHDRAW: "none",
}

# Labels that move something forward. Each must quote her.
POSITIVE = frozenset({"yes", "approve", "withdraw", "retell", "set_aside"})

# Headroom over the ~20-token JSON answer, in case the model thinks at all
# (see LLM_CLASSIFIER_EFFORT). An empty reply is read as the safe label.
_MAX_TOKENS = 1024
_PURPOSE = "parent_answer_classify"

_GUIDE: dict[str, str] = {
    OFFER: """Katha offered to read her something it wrote from her stories.
- "yes": she clearly wants to hear it now ("yes, read it", "haan, sunao",
  "சரி, படிங்க"). A short agreement on its own, as the whole reply, is also
  "yes": "ok", "okay", "theek hai", "haan ji" (Hindi), "ho", "बरं"
  (Marathi), "haa", "ભલે" (Gujarati), "sari", "சரி", "ம்" (Tamil),
  "sari", "ശരി", "ഉം", "ആ" (Malayalam), "sare", "సరే" (Telugu). Saying yes
  here only means Katha reads it to her; nothing is sent.
- "not_now": she declines or defers ("later", "not today", "abhi nahi").
- "other": anything else — she carries on with a story, changes the
  subject, answers something different, or it is unclear. An "ok" that
  leads into something else ("ok, so my father…") is "other".""",
    READBACK: """Katha read her a short card it wrote from her stories and asked
whether to send it to her child.
- "approve": she clearly agrees to sending THIS card ("yes, send it",
  "that's right, send", "haan bhej do", "அனுப்புங்க").
- "correction": she says something in it is wrong or changes a fact ("it
  was my uncle, not my father", "it was 1962"), even if she also says yes.
- "keep_private": she does not want it sent ("don't send", "keep it",
  "this is just for me", "mat bhejo").
- "not_now": she wants to decide later.
- "unclear": anything else, including "hmm", "okay okay" while carrying on
  with something else, a laugh, or praise without agreeing to send.""",
    SHARE: """Katha asked whether she would like some of her stories shared with
her child, always reading them to her first.
- "yes": she clearly agrees to sharing ("yes, share", "haan, zaroor").
- "no": she does not want her stories shared.
- "unclear": anything else, including changing the subject.""",
    CONSENT: """Katha, an AI, introduced itself and asked whether it may record
their conversations about her life and keep them for her family. This is
her consent to being recorded.
- "yes": she clearly agrees to being recorded ("yes, you can record",
  "haan, theek hai, record kar lo", "சரி, பதிவு பண்ணுங்க"). Agreeing
  to talk is not enough unless it answers this question.
- "no": she refuses or wants it to stop ("no", "I don't want this",
  "nahi chahiye", "வேண்டாம்").
- "unclear": anything else. A question back ("who are you?", "kaun ho
  aap?", "what is this about?", "where do we start?") is "unclear", even
  if it contains "ok", "fine" or "theek hai". So is a greeting, small
  talk ("I am fine" on its own), a story, "hmm", or "ok" said while
  asking something else.
A clear yes stays a yes when she adds that she is fine with it: "yes,
I'm ok", "yes, that's fine", "haan, mujhe theek hai" are "yes". The reply
may be in English even when Katha asked in another language.""",
    RETELL: """Katha told her it could not write one part of her story the way
she told it, and asked whether she would like to tell that part again, or
set the story aside.
- "retell": she wants to tell it again, or starts telling that part now
  ("yes, I'll tell you", "haan, sunao main batati hoon", "it was like
  this...", "சொல்றேன்").
- "set_aside": she wants to leave the story aside ("leave it", "never
  mind", "rehne do", "விடுங்க", "keep it aside").
- "not_now": she wants to decide later ("not today", "later", "abhi nahi").
- "unclear": anything else, including changing the subject.""",
    QUESTION_OFFER: """Her child sent her a question about something personal, and
Katha asked, without saying what it is, whether she would like to hear it
now, another day, or not at all.
- "yes": she clearly wants to hear it now ("yes, tell me", "haan, batao",
  "what did he ask?", "சொல்லுங்க", "kya poocha?"). Asking what the
  question is counts as yes.
- "no": she does not want to hear it at all ("no", "I don't want to know",
  "leave it", "mujhe nahi sunna", "வேண்டாம்", "rehne do").
- "not_now": she wants it another day ("not today", "later", "baad mein",
  "அப்புறம்").
- "unclear": anything else, including carrying on with a story, changing
  the subject, "hmm", or a laugh.""",
    WITHDRAW: """She is talking with Katha, an AI that records her life stories for
her family. Decide whether she is asking Katha to stop for good.
- "withdraw": she clearly wants Katha to stop recording her or contacting
  her altogether, or to delete what it has ("stop recording me", "don't
  call me again", "delete everything", "bas, band karo, mujhe nahi
  chahiye", "இனிமே வேண்டாம், நிறுத்துங்க").
- "pause": she wants to stop for now, not for good ("let's stop for
  today", "I'm tired, talk later", "aaj ke liye bas").
- "none": anything else. "Stop", "delete" or "don't want" inside a story,
  or said about someone else, is "none" ("my father told us to stop
  playing and come home", "I did not want to marry him").""",
}


@dataclass(frozen=True)
class Classification:
    kind: str
    label: str
    # The words of hers the label rests on; empty when it rests on nothing.
    span: str


def _normalise(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().casefold()


def build_prompt(kind: str, question: str, transcript: str) -> str:
    labels = ", ".join(f'"{label}"' for label in LABELS[kind])
    return f"""You label an elderly person's spoken reply to one question. The \
reply was transcribed from a voice note and may be in any Indian language, in \
English, or a mix.

{_GUIDE[kind]}

Be conservative. Only an explicit answer to THIS question counts. If she \
says both yes and no, or you are not sure, do not choose "yes" or \
"approve". Choosing a cautious label costs one more question; wrongly \
choosing "yes" or "approve" records her or sends her words to her family \
without her agreement.

QUESTION KATHA ASKED
{question}

HER REPLY
{transcript}

Respond with ONLY this JSON object:
{{"label": one of {labels},
  "span": "the exact words from her reply your label rests on, copied \
character for character in the original script; empty if none"}}"""


async def classify(kind: str, question: str, transcript: str) -> Classification:
    """Label her reply. Never raises; any failure is the safe label."""
    if kind not in LABELS:
        raise ValueError(f"unknown ask kind {kind!r}")
    safe = Classification(kind, SAFE[kind], "")
    if not transcript or not transcript.strip():
        return safe

    try:
        response = await llm.chat(
            [Message(role="user", content=build_prompt(kind, question, transcript))],
            max_tokens=_MAX_TOKENS,
            model=settings.LLM_CLASSIFIER_MODEL,
            effort=settings.LLM_CLASSIFIER_EFFORT,
            purpose=_PURPOSE,
        )
    except Exception:
        logger.exception("parent_answers: classifier call failed (%s)", kind)
        return safe

    parsed = parse_json_object(response.content)
    label = str(parsed.get("label", "")).strip()
    span = str(parsed.get("span", "") or "").strip()

    if label not in LABELS[kind]:
        logger.warning("parent_answers: unknown label %r for %s", label, kind)
        return safe
    quoted = bool(span) and _normalise(span) in _normalise(transcript)
    if label in POSITIVE and not quoted:
        # A yes that cannot point at her words is the model's yes, not hers.
        logger.info(
            "parent_answers: %s %r without a quotable span — treated as %s",
            kind,
            label,
            SAFE[kind],
        )
        return safe
    return Classification(kind, label, span)
