"""Extractor registry. Adding a voice command = add an extractor here + a rule in line_items.py
(+ a CommandSpec on Android). See docs/ADDING_A_COMMAND.md."""
from __future__ import annotations

from .common import ExtractionResult, FieldValue
from .damage import extract_damage
from .nameplate import extract_nameplate
from .note import extract_note

EXTRACTORS = {
    "nameplate": extract_nameplate,
    "damage": extract_damage,
    "note": extract_note,
}

NEEDS_IMAGE = {"nameplate": True, "damage": True, "note": False}

__all__ = ["EXTRACTORS", "NEEDS_IMAGE", "ExtractionResult", "FieldValue"]
