# HANDOFF.md — shared state (append-only, newest at the bottom)

Format: `## YYYY-MM-DD HH:MM — <person> — <task id>` then: done · branch/commit · check run + result · left / blocked.

## 2026-12-09 — Zineb — setup
- Done: architecture diagram, options comparison, brainstorm matrices, team kit.
- Check: commit-msg hook tested (AI trailer rejected, normal message accepted).
- Left: fork + invite Mohamed, freeze CONTRACTS.md, start PLAN.md hour 0.

## 2026-12-09 — Zineb (Claude Code) — Z1 models
- Done: `pyproject.toml` + `uv.lock` (Python 3.11), `vericlaim/models.py` (ClaimInput A/B, Evidence, EvidenceStore, AgentResult, Decision, RunTrace, ErrorState), `vericlaim/schema.py` (official JSON Schema), `tests/test_models.py`.
- Check: `uv run pytest -q` → 18 passed; `uv run ruff check .` → clean.
- Notes: format A coverage stays raw (`["dommages collision"]`); mapping to `collision_damage` belongs to the contract agent (Z3). `Evidence` forbids extra keys (stricter than the schema) so agents cannot smuggle fields.
- Agentic review (code-review, medium): 6 findings; fixed 4 (automatic needs an ev-* citation, undetermined/automatic and automatic+human-flag rejected, unknown format-A attachment types inferred from extension, fullmatch on citation IDs) → 25 tests pass. Deferred to Z2: reject attachment paths escaping data/. Accepted: schema path needs the source checkout (editable install).
- Not committed (Zineb's instruction). Z0 staged, Z1 unstaged → two separate commits later.

## 2026-12-09 — Zineb (Claude Code) — Z2 intake (branch zineb/Z2-intake)
- Done: `vericlaim/intake.py` (load_claim / load_claims / load_claims_safe, check_attachments, build_context), `AttachmentCheck` + `RunContext` added to models (additive contract change: the `ctx` every agent gets), `tests/test_intake.py`.
- Check: `uv run pytest -q` → 52 passed; ruff clean.
- Agentic review: 6 findings, 5 fixed (batch not killed by one bad claim, folder path → IntakeError, declared type vs extension mismatch rejected, format-B dict base dir, cp1252 French text accepted). 1 process item: Mohamed must approve the RunContext/AttachmentCheck contract addition in the PR.
- For Mohamed's agents: use `ctx.usable_attachments(claim, "pdf"|"image")`; never open claim paths directly.
- Not committed yet; waiting for Zineb's review.
