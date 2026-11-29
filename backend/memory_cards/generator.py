from __future__ import annotations

import io
import logging
from functools import lru_cache
from typing import Optional

from PIL import Image, ImageDraw, ImageFont, features

logger = logging.getLogger(__name__)

_CARD_SIZE = 1080
_MARGIN = 80

_BG_COLOR = "#FDF6EC"
_QUOTE_COLOR = "#2C2C2C"
_MUTED_COLOR = "#6B5B4E"
_WORDMARK_COLOR = "#C8956C"

_FONTS_DIR = __file__.rsplit("/", 1)[0] + "/fonts"


# Katha's users speak and code-mix across Indian scripts (see PRD 2.3 / TC-06),
# so quotes routinely contain Devanagari or Tamil text mid-sentence. A single
# Latin-only face like base Noto Serif renders those runs as tofu boxes, which
# would break the product's signature "see your parent's own words" moment.
# We resolve a font per word by its dominant Unicode script and fall back to
# the Latin face for everything else (English, digits, punctuation).
def _noto(family: str, prefix: str = "NotoSerif") -> dict:
    return {
        "regular": f"{prefix}{family}-Regular.ttf",
        "bold": f"{prefix}{family}-Bold.ttf",
    }


# One entry per script Katha can be spoken in. Anything missing here fell
# through to the Latin face, which has no Indic glyphs — so a Malayalam
# quote rendered as a row of tofu boxes while the card around it looked
# perfect. That was eight of the twelve supported languages.
_FONT_FILES = {
    "latin": _noto(""),
    "devanagari": _noto("Devanagari"),
    "tamil": _noto("Tamil"),
    "telugu": _noto("Telugu"),
    "kannada": _noto("Kannada"),
    "malayalam": _noto("Malayalam"),
    "bengali": _noto("Bengali"),
    "gujarati": _noto("Gujarati"),
    "gurmukhi": _noto("Gurmukhi"),
    "oriya": _noto("Oriya"),
    # Urdu is set in Nastaliq, not a serif Naskh. Urdu readers expect it,
    # and it is what Noto ships for the language.
    "arabic": _noto("Urdu", prefix="NotoNastaliq"),
}

# Unicode blocks, in codepoint order. A table rather than an if-chain
# because the next script to add should be one line, and because the
# ranges are easier to check against the standard when they sit together.
_SCRIPT_RANGES: tuple[tuple[int, int, str], ...] = (
    (0x0600, 0x06FF, "arabic"),  # Arabic, which Urdu is written in
    (0x0750, 0x077F, "arabic"),  # Arabic Supplement
    (0x0900, 0x097F, "devanagari"),  # Hindi, Marathi
    (0x0980, 0x09FF, "bengali"),
    (0x0A00, 0x0A7F, "gurmukhi"),  # Punjabi
    (0x0A80, 0x0AFF, "gujarati"),
    (0x0B00, 0x0B7F, "oriya"),
    (0x0B80, 0x0BFF, "tamil"),
    (0x0C00, 0x0C7F, "telugu"),
    (0x0C80, 0x0CFF, "kannada"),
    (0x0D00, 0x0D7F, "malayalam"),
    (0xFB50, 0xFDFF, "arabic"),  # Arabic Presentation Forms-A
    (0xFE70, 0xFEFF, "arabic"),  # Arabic Presentation Forms-B
)

_LINE_SPACING = 14
_SPACE_WIDTH_RATIO = 0.28  # fraction of font size used as inter-word gap


def _script_for_char(ch: str) -> Optional[str]:
    """Return the script bucket for a character, or None if script-neutral
    (whitespace, digits, punctuation) — callers should ignore neutral chars
    when deciding a word's dominant script.

    The `isalpha()` fallback to Latin is why a missing range was invisible:
    Malayalam letters are alphabetic, so they were confidently routed to a
    font with no glyph for them rather than failing in any way a developer
    would notice."""
    codepoint = ord(ch)
    for start, end, script in _SCRIPT_RANGES:
        if start <= codepoint <= end:
            return script
    if ch.isalpha():
        return "latin"
    return None


def _script_for_word(word: str) -> str:
    """Pick the dominant script for a word by counting script-bearing chars."""
    counts: dict[str, int] = {}
    for ch in word:
        script = _script_for_char(ch)
        if script:
            counts[script] = counts.get(script, 0) + 1
    if not counts:
        return "latin"
    return max(counts, key=lambda s: counts[s])


# Complex text layout. Indic scripts need the font's GSUB/GPOS tables
# applied — conjuncts formed, pre-base vowel signs moved in front of the
# consonant they follow in memory — and Pillow only does that when it was
# built against libraqm (HarfBuzz + FriBidi). Without it a pre-base matra
# is drawn after its consonant, Tamil vowel signs render as dotted
# circles, and Urdu is not reordered right-to-left at all.
#
# Devanagari is the trap here: Noto's i-matra glyph overhangs to the left,
# so simple Hindi strings LOOK correct without shaping and only break on
# conjuncts. The objective check is that "कि" renders identically to "िक"
# — see tests/test_card_shaping.py.
_HAS_RAQM = features.check("raqm")
_LAYOUT = ImageFont.Layout.RAQM if _HAS_RAQM else ImageFont.Layout.BASIC

if not _HAS_RAQM:
    logger.error(
        "Pillow has no libraqm, so Indic text on memory cards will not be "
        "shaped: conjuncts stay unformed and vowel signs sit in the wrong "
        "place. The production image installs it (backend/Dockerfile); a "
        "plain `pip install Pillow` wheel does not."
    )


@lru_cache(maxsize=32)
def _load_font(script: str, weight: str, size: int) -> ImageFont.FreeTypeFont:
    filename = _FONT_FILES.get(script, _FONT_FILES["latin"])[weight]
    return ImageFont.truetype(f"{_FONTS_DIR}/{filename}", size, layout_engine=_LAYOUT)


def _measure(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont) -> int:
    bbox = draw.textbbox((0, 0), text, font=font)
    return bbox[2] - bbox[0]


def _layout_words(
    draw: ImageDraw.ImageDraw, text: str, weight: str, size: int
) -> list[tuple[str, ImageFont.FreeTypeFont, int]]:
    """Split text into (word, font, width) tuples, one font per word."""
    words = text.split()
    layout = []
    for word in words:
        font = _load_font(_script_for_word(word), weight, size)
        layout.append((word, font, _measure(draw, word, font)))
    return layout


def _wrap_words(
    words: list[tuple[str, ImageFont.FreeTypeFont, int]],
    max_width: int,
    space_width: int,
) -> list[list[tuple[str, ImageFont.FreeTypeFont, int]]]:
    if not words:
        return []

    lines: list[list[tuple[str, ImageFont.FreeTypeFont, int]]] = []
    current: list[tuple[str, ImageFont.FreeTypeFont, int]] = [words[0]]
    current_width = words[0][2]
    for word_entry in words[1:]:
        candidate_width = current_width + space_width + word_entry[2]
        if candidate_width <= max_width:
            current.append(word_entry)
            current_width = candidate_width
        else:
            lines.append(current)
            current = [word_entry]
            current_width = word_entry[2]
    lines.append(current)
    return lines


def _draw_centered_line(
    draw: ImageDraw.ImageDraw,
    line: list[tuple[str, ImageFont.FreeTypeFont, int]],
    y: int,
    space_width: int,
    fill: str,
) -> None:
    total_width = sum(w for _, _, w in line) + space_width * (len(line) - 1)
    x = (_CARD_SIZE - total_width) // 2
    for word, font, width in line:
        draw.text((x, y), word, font=font, fill=fill)
        x += width + space_width


# ── Conversation card ("Did you know?", CONVERSATION_CARDS.md §7.5) ─────────

_CONV_WIDTH = 1080
_CONV_HEIGHT = 1350  # 4:5
_CONV_BOX_COLOR = "#F3E6D3"
# Tried in order until everything fits. The card carries exactly the words
# she approved, so it is shrunk to fit, never cut.
_CONV_SCALES = (1.0, 0.9, 0.8, 0.7, 0.6)


class CardTooLong(ValueError):
    """The approved text does not fit even at the smallest size."""


def _wrap(
    draw: ImageDraw.ImageDraw, text: str, weight: str, size: int, width: int
) -> list[list[tuple[str, ImageFont.FreeTypeFont, int]]]:
    words = _layout_words(draw, text, weight, size)
    return _wrap_words(words, width, int(size * _SPACE_WIDTH_RATIO))


def _block_height(lines: list, size: int) -> int:
    return len(lines) * (size + _LINE_SPACING)


def _draw_block(
    draw: ImageDraw.ImageDraw,
    lines: list,
    y: int,
    size: int,
    fill: str,
    *,
    left: Optional[int] = None,
) -> int:
    """Draw wrapped lines, centred (or from `left`); returns the y below."""
    space_width = int(size * _SPACE_WIDTH_RATIO)
    for line in lines:
        if left is None:
            _draw_centered_line(draw, line, y, space_width, fill)
        else:
            x = left
            for word, font, width in line:
                draw.text((x, y), word, font=font, fill=fill)
                x += width + space_width
        y += size + _LINE_SPACING
    return y


def render_conversation_card(
    *,
    hook: str,
    excerpt: str,
    call_prompt: str,
    parent_title: str,
    language_name: str,
    original_quote: Optional[str] = None,
    original_quote_gloss: Optional[str] = None,
) -> bytes:
    """A 1080x1350 "Did you know?" card. Raises CardTooLong rather than
    truncating the words she approved."""
    for scale in _CONV_SCALES:
        image = _try_conversation_card(
            scale,
            hook=hook,
            excerpt=excerpt,
            call_prompt=call_prompt,
            parent_title=parent_title,
            language_name=language_name,
            original_quote=original_quote,
            original_quote_gloss=original_quote_gloss,
        )
        if image is not None:
            buffer = io.BytesIO()
            image.save(buffer, format="PNG")
            return buffer.getvalue()
    raise CardTooLong("the card's text does not fit at any size")


def _try_conversation_card(scale: float, **text) -> Optional[Image.Image]:
    width, height = _CONV_WIDTH, _CONV_HEIGHT
    image = Image.new("RGB", (width, height), color=_BG_COLOR)
    draw = ImageDraw.Draw(image)
    inner = width - 2 * _MARGIN
    box_pad = 40

    def size(base: int) -> int:
        return max(16, int(base * scale))

    header_size, hook_size, excerpt_size = size(36), size(44), size(32)
    quote_size, gloss_size = size(32), size(24)
    box_label_size, prompt_size, footer_size = size(22), size(34), 20

    # The hook usually starts "Did you know", and then it is the header;
    # repeating it above reads as a stutter. A hook that answers a child's
    # question ("You asked Amma…") gets the header.
    header = (
        []
        if text["hook"].lower().startswith("did you know")
        else _wrap(draw, "Did you know?", "bold", header_size, inner)
    )
    hook = _wrap(draw, text["hook"], "bold", hook_size, inner)
    excerpt = _wrap(draw, f"“{text['excerpt']}”", "regular", excerpt_size, inner)
    quote = (
        _wrap(draw, text["original_quote"], "regular", quote_size, inner)
        if text.get("original_quote")
        else []
    )
    gloss = (
        _wrap(draw, f"({text['original_quote_gloss']})", "regular", gloss_size, inner)
        if text.get("original_quote_gloss")
        else []
    )
    box_inner = inner - 2 * box_pad
    box_label = _wrap(draw, "On your next call", "bold", box_label_size, box_inner)
    prompt = _wrap(draw, text["call_prompt"], "bold", prompt_size, box_inner)

    language = text["language_name"]
    footer_text = f"Shared with {text['parent_title']}'s permission"
    if language and language.lower() != "english":
        footer_text += f" · translated from {language}"
    footer_text += " · katha.life"
    footer = _wrap(draw, footer_text, "regular", footer_size, inner)

    gap = int(36 * scale)
    box_height = (
        2 * box_pad
        + _block_height(box_label, box_label_size)
        + 8
        + _block_height(prompt, prompt_size)
    )
    content = (
        (_block_height(header, header_size) + gap if header else 0)
        + _block_height(hook, hook_size)
        + gap
        + _block_height(excerpt, excerpt_size)
        + (gap // 2 + _block_height(quote, quote_size) if quote else 0)
        + (_block_height(gloss, gloss_size) if gloss else 0)
        + gap
        + box_height
    )
    footer_top = height - _MARGIN - _block_height(footer, footer_size)
    if _MARGIN + content > footer_top - gap:
        return None

    y = _MARGIN + max(0, (footer_top - gap - _MARGIN - content) // 2)
    if header:
        y = _draw_block(draw, header, y, header_size, _WORDMARK_COLOR)
        y += gap
    y = _draw_block(draw, hook, y, hook_size, _QUOTE_COLOR)
    y += gap
    y = _draw_block(draw, excerpt, y, excerpt_size, _QUOTE_COLOR)
    if quote:
        y += gap // 2
        y = _draw_block(draw, quote, y, quote_size, _QUOTE_COLOR)
    if gloss:
        y = _draw_block(draw, gloss, y, gloss_size, _MUTED_COLOR)
    y += gap

    draw.rounded_rectangle(
        [(_MARGIN, y), (width - _MARGIN, y + box_height)],
        radius=24,
        fill=_CONV_BOX_COLOR,
    )
    inner_y = _draw_block(
        draw,
        box_label,
        y + box_pad,
        box_label_size,
        _MUTED_COLOR,
        left=_MARGIN + box_pad,
    )
    _draw_block(
        draw, prompt, inner_y + 8, prompt_size, _QUOTE_COLOR, left=_MARGIN + box_pad
    )

    _draw_block(draw, footer, footer_top, footer_size, _MUTED_COLOR)
    return image
