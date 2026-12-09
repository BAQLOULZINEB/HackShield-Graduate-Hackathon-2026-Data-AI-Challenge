"""Z2 — claim intake (formats A and B) and attachment checks."""

import json
import shutil
from pathlib import Path

import pytest

from vericlaim.intake import (
    DATA_ROOT,
    IntakeError,
    build_context,
    check_attachments,
    load_claim,
    load_claims,
    load_claims_safe,
)
from vericlaim.models import ErrorState

SAMPLE = DATA_ROOT / "sample-claim"
SYN = DATA_ROOT / "synthetic-dataset"


@pytest.fixture
def data_copy(tmp_path: Path) -> Path:
    """A throwaway copy of data/ so perturbations never touch the organizers' files."""
    root = tmp_path / "data"
    shutil.copytree(SAMPLE, root / "sample-claim")
    shutil.copytree(SYN, root / "synthetic-dataset")
    return root


def _states(checks):
    return {c.path: (c.status, c.state) for c in checks}


# --- happy paths ---------------------------------------------------------------------


def test_sample_claim_format_a_loads_and_all_files_ok():
    claim = load_claim(SAMPLE / "claim.json")
    assert claim.source_format == "A" and claim.claim_id == "CLM-DEMO-001"
    checks = check_attachments(claim)
    assert len(checks) == 4 and all(c.status == "ok" and c.state is None for c in checks)


def test_synthetic_claims_format_b_load_with_policies():
    claims = load_claims(SYN / "claims.json")
    assert [c.claim_id for c in claims] == ["CLM-SYN-001", "CLM-SYN-002", "CLM-SYN-003", "CLM-SYN-004"]
    assert all(c.policy is not None for c in claims)
    for claim in claims:
        assert all(c.status == "ok" for c in check_attachments(claim))


def test_load_claim_on_list_file_is_rejected_with_hint():
    with pytest.raises(IntakeError, match="load_claims"):
        load_claim(SYN / "claims.json")


def test_dict_input_format_b():
    raw = json.loads((SYN / "claims.json").read_text(encoding="utf-8"))[0]
    claim = load_claim(raw, base_dir=SYN)
    assert claim.policy is not None and claim.policy.policy_id == "POL-SYN-AUTO-001"


def test_build_context_exposes_only_usable_files(data_copy):
    (data_copy / "sample-claim" / "damage-front-bumper.svg").unlink()
    claim = load_claim(data_copy / "sample-claim" / "claim.json")
    ctx = build_context(claim, data_root=data_copy)
    images = ctx.usable_attachments(claim, "image")
    assert [a.path for a in images] == ["damage-left-side.svg", "damage-rear-view.svg"]
    assert [a.path for a in ctx.usable_attachments(claim, "pdf")] == ["repair-estimate.txt"]


# --- fatal claim errors --------------------------------------------------------------


@pytest.mark.parametrize(
    "raw",
    [
        {"claim_id": "X", "something": 1},  # unknown format
        {"policy_id": "POL-SYN-AUTO-001", "incident": {"type": "collision"}},  # no claim_id, no date
        {"claim_id": "X", "policy_id": "P", "incident": {"date": "not-a-date"}},
        {"claim_id": "X", "policy_id": "P", "incident": {"date": "2026-11-17"}, "estimated_amount_eur": -5},
        {"claim_id": "X", "policy": "POL-1", "incident": {"date": "2026-11-17", "estimated_amount_eur": 10}},
    ],
)
def test_invalid_claims_raise_invalid_input(raw):
    with pytest.raises(IntakeError) as exc:
        load_claim(raw, base_dir=SYN)
    assert exc.value.state is ErrorState.INVALID_INPUT


def test_invalid_json_file(tmp_path):
    bad = tmp_path / "claim.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(IntakeError) as exc:
        load_claim(bad)
    assert exc.value.state is ErrorState.INVALID_INPUT


def test_missing_claim_file():
    with pytest.raises(IntakeError):
        load_claim(DATA_ROOT / "does-not-exist.json")


# --- attachment perturbations --------------------------------------------------------


def test_removed_attachment_is_missing_but_claim_still_loads(data_copy):
    (data_copy / "sample-claim" / "repair-estimate.txt").unlink()
    claim = load_claim(data_copy / "sample-claim" / "claim.json")
    states = _states(check_attachments(claim, data_root=data_copy))
    assert states["repair-estimate.txt"] == ("missing", ErrorState.INVALID_INPUT)
    assert states["damage-left-side.svg"] == ("ok", None)


@pytest.mark.parametrize(
    ("filename", "content"),
    [
        ("damage-left-side.svg", b"<svg><unclosed"),
        ("repair-estimate.txt", b""),
        ("repair-estimate.txt", b"\xff\xfe\x00\x81garbage\x9d"),
    ],
)
def test_corrupt_or_empty_files_are_low_quality(data_copy, filename, content):
    (data_copy / "sample-claim" / filename).write_bytes(content)
    claim = load_claim(data_copy / "sample-claim" / "claim.json")
    states = _states(check_attachments(claim, data_root=data_copy))
    assert states[filename] == ("unreadable", ErrorState.LOW_QUALITY)


def test_fake_pdf_is_low_quality(data_copy):
    fake = data_copy / "sample-claim" / "estimate.pdf"
    fake.write_bytes(b"this is not a pdf")
    raw = json.loads((data_copy / "sample-claim" / "claim.json").read_text(encoding="utf-8"))
    raw["attachments"] = [{"type": "pdf", "path": "estimate.pdf"}]
    claim = load_claim(raw, base_dir=data_copy / "sample-claim")
    assert _states(check_attachments(claim, data_root=data_copy))["estimate.pdf"] == (
        "unreadable",
        ErrorState.LOW_QUALITY,
    )


def test_unsupported_extension_is_invalid_input(data_copy):
    (data_copy / "sample-claim" / "notes.docx").write_bytes(b"PK")
    raw = json.loads((data_copy / "sample-claim" / "claim.json").read_text(encoding="utf-8"))
    raw["attachments"] = [{"type": "document", "path": "notes.docx"}]
    claim = load_claim(raw, base_dir=data_copy / "sample-claim")
    assert _states(check_attachments(claim, data_root=data_copy))["notes.docx"] == (
        "unsupported",
        ErrorState.INVALID_INPUT,
    )


@pytest.mark.parametrize("path", ["../../.env", "../../../secret.txt"])
def test_paths_escaping_data_root_are_refused_without_reading(data_copy, path):
    secret = data_copy.parent / ".env"
    secret.write_text("LLM_API_KEY=should-never-be-read", encoding="utf-8")
    raw = json.loads((data_copy / "sample-claim" / "claim.json").read_text(encoding="utf-8"))
    raw["attachments"] = [{"type": "pdf", "path": path}]
    claim = load_claim(raw, base_dir=data_copy / "sample-claim")
    check = check_attachments(claim, data_root=data_copy)[0]
    assert (check.status, check.state) == ("outside_data_root", ErrorState.INVALID_INPUT)
    assert "should-never-be-read" not in check.detail


def test_absolute_path_outside_data_root_refused(data_copy, tmp_path):
    outside = tmp_path / "elsewhere.txt"
    outside.write_text("x", encoding="utf-8")
    raw = json.loads((data_copy / "sample-claim" / "claim.json").read_text(encoding="utf-8"))
    raw["attachments"] = [{"type": "pdf", "path": str(outside)}]
    claim = load_claim(raw, base_dir=data_copy / "sample-claim")
    assert check_attachments(claim, data_root=data_copy)[0].status == "outside_data_root"


def test_unknown_policy_loads_with_issue(data_copy):
    raw = json.loads((data_copy / "synthetic-dataset" / "claims.json").read_text(encoding="utf-8"))[0]
    raw["policy_id"] = "POL-DOES-NOT-EXIST"
    claim = load_claim(raw, base_dir=data_copy / "synthetic-dataset")
    assert claim.policy is None
    ctx = build_context(claim, data_root=data_copy)
    assert any("POL-DOES-NOT-EXIST" in i for i in ctx.issues)


# --- review fixes --------------------------------------------------------------------


def test_load_claims_safe_keeps_valid_claims_when_one_is_broken(data_copy):
    path = data_copy / "synthetic-dataset" / "claims.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw[2]["incident"]["date"] = "2026-13-45"
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(IntakeError):
        load_claims(path)
    results = load_claims_safe(path)
    assert [cid for cid, _ in results] == ["CLM-SYN-001", "CLM-SYN-002", "CLM-SYN-003", "CLM-SYN-004"]
    assert isinstance(results[2][1], IntakeError)
    assert sum(not isinstance(r, IntakeError) for _, r in results) == 3


def test_folder_as_claim_path_is_intake_error():
    with pytest.raises(IntakeError):
        load_claim(SAMPLE)


def test_declared_type_mismatching_extension_is_rejected(data_copy):
    raw = json.loads((data_copy / "sample-claim" / "claim.json").read_text(encoding="utf-8"))
    raw["attachments"] = [{"type": "pdf", "path": "damage-left-side.svg"}]
    claim = load_claim(raw, base_dir=data_copy / "sample-claim")
    check = check_attachments(claim, data_root=data_copy)[0]
    assert (check.status, check.state) == ("unsupported", ErrorState.INVALID_INPUT)
    assert "image" in check.detail


def test_format_b_dict_defaults_to_synthetic_dataset_folder():
    raw = json.loads((SYN / "claims.json").read_text(encoding="utf-8"))[0]
    claim = load_claim(raw)
    assert all(c.status == "ok" for c in check_attachments(claim))


def test_cp1252_french_estimate_is_readable(data_copy):
    est = data_copy / "sample-claim" / "repair-estimate.txt"
    est.write_bytes("Véhicule: modèle VC-01\nMontant total TTC: 1850 €\n".encode("cp1252"))
    claim = load_claim(data_copy / "sample-claim" / "claim.json")
    states = _states(check_attachments(claim, data_root=data_copy))
    assert states["repair-estimate.txt"] == ("ok", None)
