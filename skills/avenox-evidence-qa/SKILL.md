---
name: avenox-evidence-qa
description: Quality assurance and evidence verification discipline based on Avenox-Hermes notes. Enforces artifact validation (existence, count, hash, size) and the 5-rule QA convergence contract (verdict derived by code, warnings never block, max 2 rounds, no double jeopardy, clean context). Use when verifying outputs, reviewing content/code, or running QA gates.
---

# Avenox Evidence & QA Convergence Skill

This skill enforces strict verification standards and prevents infinite QA polishing loops.

## When to Use
- Validating any generated code, documentation, media, or data artifacts.
- Performing quality reviews before reporting completion to the operator.
- Preventing endless revision cycles ("infinite polishing loop").

---

## Part 1: Evidence Discipline (Kanıt Disiplini)

### The 3 Falsehoods to Guard Against
1. **Green Status Illusion:** A command returning status 0 or a process showing `active` does not mean the output exists.
2. **Checkmark Illusion:** A CLI printing `✓ Complete!` without verified state changes is not evidence.
3. **"Created" Claim:** Stating "15 images generated" or "API updated" without verifying the disk or remote state is a hallucination.

### Mandatory 5-Point Acceptance Checklist
Before marking any deliverable as complete:
- [ ] **Physical File Exists:** Verify with `test -f <path>` or local file inspection.
- [ ] **Quantity Check:** Count artifacts directly (e.g. `ls *.png | wc -l == expected`).
- [ ] **Integrity & Size Check:** Ensure files are not empty and exceed minimum size thresholds (e.g. image > 10KB, text > 0 bytes). Compute checksums (`md5sum` or `sha256sum`).
- [ ] **Remote State Read-Back:** If mutating an external API/DB, read back the mutated entity to confirm.
- [ ] **Unknown Metrics Rule:** Never invent private metrics (views, CTR, earnings). Record `null` or "unknown".

---

## Part 2: QA Convergence Contract (5 Rules)

### Rule 1: Verdict Is Derived by Code, Never by Opinion
Do NOT ask an LLM: *"Does this pass or revise?"* Models will always find something to tweak.
- Collect findings as a structured list: `[{"severity": "error"|"warning"|"reject", "message": "..."}]`
- Algorithmic Verdict:
  * If any `severity == "error"`: **`revise`**
  * If only `severity == "warning"`: **`pass`**
  * If `severity == "reject"`: **`halt/escalate`**

### Rule 2: Warnings NEVER Block
- `error`: Factual inaccuracy, broken link, broken code, policy violation -> Blocks execution.
- `warning`: Tone suggestion, rhythm, minor phrasing preference -> Does NOT block. Passed to human operator receipt.

### Rule 3: Hard Budget: Maximum 2 Rounds
- **Round 1:** Full review against explicit criteria. Generates `required_changes` for errors only.
- **Round 2:** Checks ONLY the fixes requested in Round 1.
- **Round 3:** DOES NOT EXIST. If Round 2 still fails, stop the automated pipeline and escalate to the human operator.

### Rule 4: No Double Jeopardy (Yeniden Dava Açılamaz)
Round 2 CANNOT raise new stylistic complaints against text or sections that were accepted in Round 1. Only actual regressions or unresolved Round 1 errors can be cited.

### Rule 5: Clean Context & Honest Filenames
- The QA evaluator must NOT see the author's internal reasoning or scratchpad. Evaluate only the raw source, generated output, and criteria.
- Never use names like `qa-final.json` or `qa-approved.json` during in-progress runs. Name rounds honestly: `qa-round-1.json`, `qa-round-2.json`.
