"""Claim intake: load formats A and B, then check every attachment without crashing.

Fatal problems with the claim itself raise ``IntakeError(state=invalid_input)``.
Problems with a single attachment never raise: they are reported as an
``AttachmentCheck`` so the pipeline keeps a usable state (C-03 → human review).
"""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from vericlaim.models import (
    Attachment,
    AttachmentCheck,
    ClaimInput,
    ErrorState,
    Policy,
    RunContext,
)

DATA_ROOT = Path(__file__).resolve().parents[1] / "data"
MAX_ATTACHMENT_BYTES = 25 * 1024 * 1024
_ALLOWED_CONTROL = frozenset({chr(9), chr(10), chr(13)})  # tab, LF, CR

_MAGIC = {
    ".pdf": (b"%PDF",),
    ".png": (b"\x89PNG",),
    ".jpg": (b"\xff\xd8",),
    ".jpeg": (b"\xff\xd8",),
    ".webp": (b"RIFF",),
}


class IntakeError(Exception):
    """The claim cannot be read at all. Carries the error state for the pipeline."""

    def __init__(self, message: str, state: ErrorState = ErrorState.INVALID_INPUT):
        super().__init__(message)
        self.state = state


# --- loading -------------------------------------------------------------------------


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise IntakeError(f"claim file not found: {path.name}") from exc
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise IntakeError(f"claim file is not valid JSON: {path.name}: {exc}") from exc
    except OSError as exc:  # a folder, a locked file, ...
        raise IntakeError(f"cannot read claim file {path.name}: {exc.strerror or exc}") from exc


def _load_policies(base_dir: Path) -> list[Policy]:
    path = base_dir / "policies.json"
    if not path.exists():
        return []
    try:
        return [Policy.model_validate(p) for p in _read_json(path)]
    except ValidationError as exc:
        raise IntakeError(f"policies.json is invalid: {exc.error_count()} error(s)") from exc


def _detect_format(raw: dict[str, Any]) -> str:
    incident = raw.get("incident")
    if isinstance(raw.get("policy"), dict) or (
        isinstance(incident, dict) and "estimated_amount_eur" in incident
    ):
        return "A"
    if "policy_id" in raw:
        return "B"
    raise IntakeError("unknown claim format: expected an embedded 'policy' (format A) or a 'policy_id' (B)")


def load_claim(
    source: str | Path | dict[str, Any],
    base_dir: Path | None = None,
    policies: list[Policy] | None = None,
) -> ClaimInput:
    """Load one claim from a JSON file or a dict. ``base_dir`` anchors relative attachment paths."""
    if isinstance(source, dict):
        raw: Any = source
        if base_dir is None:  # format B paths are relative to the synthetic dataset folder
            base_dir = DATA_ROOT / ("synthetic-dataset" if "policy_id" in source else "sample-claim")
    else:
        path = Path(source)
        raw = _read_json(path)
        base_dir = base_dir or path.parent
    if isinstance(raw, list):
        raise IntakeError("this file holds a list of claims: use load_claims()")
    if not isinstance(raw, dict):
        raise IntakeError("a claim must be a JSON object")

    fmt = _detect_format(raw)
    try:
        if fmt == "A":
            return ClaimInput.from_format_a(raw, base_dir=base_dir)
        pols = policies if policies is not None else _load_policies(base_dir)
        return ClaimInput.from_format_b(raw, pols, base_dir=base_dir)
    except (ValidationError, KeyError, TypeError, AttributeError) as exc:
        detail = f"{exc.error_count()} validation error(s)" if isinstance(exc, ValidationError) else repr(exc)
        raise IntakeError(f"claim {raw.get('claim_id', '?')} is invalid: {detail}") from exc


def load_claims(path: str | Path) -> list[ClaimInput]:
    """Load a format-B list file (e.g. data/synthetic-dataset/claims.json)."""
    path = Path(path)
    raw = _read_json(path)
    if not isinstance(raw, list):
        return [load_claim(path)]
    policies = _load_policies(path.parent)
    return [load_claim(item, base_dir=path.parent, policies=policies) for item in raw]


def load_claims_safe(path: str | Path) -> list[tuple[str, ClaimInput | IntakeError]]:
    """Like load_claims, but one broken claim does not stop the others: (claim_id, claim or error)."""
    path = Path(path)
    raw = _read_json(path)
    items = raw if isinstance(raw, list) else [raw]
    policies = _load_policies(path.parent)
    results: list[tuple[str, ClaimInput | IntakeError]] = []
    for item in items:
        cid = str(item.get("claim_id", "?")) if isinstance(item, dict) else "?"
        try:
            results.append((cid, load_claim(item, base_dir=path.parent, policies=policies)))
        except IntakeError as exc:
            results.append((cid, exc))
    return results


# --- attachment checks ---------------------------------------------------------------


def _decode_text(data: bytes) -> str:
    """UTF-8 first, then cp1252 (common for French garage exports). Raises UnicodeDecodeError."""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        text = data.decode("cp1252")  # strict: undefined bytes still raise
        if any(ord(c) < 32 and c not in _ALLOWED_CONTROL for c in text):
            raise UnicodeDecodeError("cp1252", data, 0, 1, "control characters in text") from None
        return text


def _content_problem(path: Path) -> str | None:
    """Return why a file is unusable, or None if it looks readable. Never raises."""
    try:
        size = path.stat().st_size
        if size == 0:
            return "empty file"
        if size > MAX_ATTACHMENT_BYTES:
            return f"file too large ({size} bytes)"
        suffix = path.suffix.lower()
        if suffix == ".svg":
            ET.parse(path)  # stdlib parser does not resolve external entities
        elif suffix == ".txt":
            _decode_text(path.read_bytes())
        elif suffix in _MAGIC:
            with path.open("rb") as fh:
                head = fh.read(8)
            if not head.startswith(_MAGIC[suffix]):
                return f"content does not match the {suffix} format"
    except ET.ParseError as exc:
        return f"malformed SVG: {exc}"
    except UnicodeDecodeError:
        return "text is not valid UTF-8"
    except OSError as exc:
        return f"cannot read file: {exc.strerror}"
    return None


def check_attachments(claim: ClaimInput, data_root: Path | None = None) -> list[AttachmentCheck]:
    root = (data_root or DATA_ROOT).resolve()
    checks: list[AttachmentCheck] = []
    for att in claim.attachments:
        p = Path(att.path)
        full = (p if p.is_absolute() else claim.base_dir / p).resolve()

        def check(status: str, state: ErrorState | None = None, detail: str = "", att=att) -> AttachmentCheck:
            return AttachmentCheck(path=att.path, type=att.type, status=status, state=state, detail=detail)

        if not full.is_relative_to(root):
            checks.append(check("outside_data_root", ErrorState.INVALID_INPUT, "path leaves the data folder"))
        elif att.type == "unknown":
            checks.append(check("unsupported", ErrorState.INVALID_INPUT, f"unsupported type {p.suffix!r}"))
        elif (inferred := Attachment.from_path(att.path).type) not in ("unknown", att.type):
            msg = f"declared {att.type} but the file extension says {inferred}"
            checks.append(check("unsupported", ErrorState.INVALID_INPUT, msg))
        elif not full.is_file():
            checks.append(check("missing", ErrorState.INVALID_INPUT, "attachment not found"))
        elif problem := _content_problem(full):
            checks.append(check("unreadable", ErrorState.LOW_QUALITY, problem))
        else:
            checks.append(check("ok"))
    return checks


def build_context(claim: ClaimInput, data_root: Path | None = None) -> RunContext:
    """The ``ctx`` passed to every agent: usable files and intake issues."""
    root = data_root or DATA_ROOT
    checks = check_attachments(claim, data_root=root)
    issues = [f"{c.path}: {c.status} ({c.detail})" for c in checks if not c.usable]
    if claim.policy is None:
        issues.append(f"policy {claim.policy_id or '?'} not found")
    return RunContext(data_root=root, checks={c.path: c for c in checks}, issues=issues)
