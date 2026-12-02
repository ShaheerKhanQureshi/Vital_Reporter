"""Explicit, approved mapping for the Vital Set module (Report 2).

Nothing here is a confirmed source column name: the mapping is supplied by an administrator after the
real set-level source data has been inspected (see docs/DATA_DICTIONARY.md). Without a valid mapping the
set report is marked "Cannot Calculate".
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Optional

MODELS = {
    "A": "Explicit set identifier: count distinct verified set identifiers per monitoring event",
    "B": "Authoritative event-level set count: use the validated numeric count supplied per event",
}


@dataclass(frozen=True)
class SetSchema:
    model: str                              # "A" or "B"   (model C intentionally unsupported until approved)
    event_id_column: str                    # exact header: monitoring event identifier within a visit
    set_id_column: Optional[str] = None     # exact header (model A)
    set_count_column: Optional[str] = None  # exact header (model B)
    approved_by: str = ""
    approved_on: str = ""

    def validate(self) -> list:
        errs = []
        if self.model not in MODELS:
            errs.append("model must be 'A' or 'B' (model C requires a documented clinical definition)")
        if not self.event_id_column:
            errs.append("event_id_column is required")
        if self.model == "A" and not self.set_id_column:
            errs.append("model A requires set_id_column")
        if self.model == "B" and not self.set_count_column:
            errs.append("model B requires set_count_column")
        if not self.approved_by:
            errs.append("approved_by is required: the mapping must be an approved definition")
        return errs

    @property
    def extra_columns(self) -> list:
        return [c for c in (self.event_id_column, self.set_id_column, self.set_count_column) if c]


def load_set_schema(path: str) -> Optional[SetSchema]:
    """Load ``set_schema.json``; returns None when the file does not exist."""
    if not path or not os.path.isfile(path):
        return None
    with open(path, "r", encoding="utf-8") as fh:
        d = json.load(fh)
    return SetSchema(**{k: d.get(k) for k in ("model", "event_id_column", "set_id_column", "set_count_column",
                                                "approved_by", "approved_on") if k in d})
