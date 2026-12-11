---
name: avenox-draft-gate
description: Enforces the draft-only publishing pattern and irreversible action approval gates from Avenox-Hermes notes. Guarantees that external publishing, social posts, emails, payments, and remote state mutations remain in draft mode with operator receipts unless explicitly authorized by a human.
---

# Avenox Draft-Only & Approval Gate Skill

This skill enforces strict boundaries between autonomous local execution and irreversible external actions.

## Core Principle
Publishing or mutating external public services is the **only truly irreversible step** in an autonomous pipeline. 

```json
{
  "mod": "yalnizca_taslak",
  "zamanlamaya_izin": false,
  "planlamaya_izin": false,
  "insan_yayini_gerekli": true
}
```

---

## Operational Directives

### 1. Default to Draft Mode
- For any social post, newsletter, blog post, external webhook, or public message: default to local draft or platform draft status.
- Tool wrappers must block direct external publishing before sending network requests.

### 2. "Scheduling Is Publishing" (Zamanlamak Yayınlamaktır)
- Never bypass the approval gate by "scheduling" a post for a future date.
- If a platform will execute the publication automatically without human review, scheduling IS publishing.
- Scheduled items require the exact same explicit approval as immediate publishing.

### 3. Human Approval Ticket Protocol
When an irreversible action is necessary:
1. Do not execute the network call.
2. Generate an **Operator Receipt / Approval Request** containing:
   - **Target:** Endpoint, account, or recipient.
   - **Proposed Content / Payload:** Exact preview of text, media, or payload.
   - **Provenance:** Source file paths, author model, QA verification hash.
   - **Blast Radius:** Why this cannot be undone and what would happen if rolled back.
   - **Exact Execution Command:** The specific shell or tool command the operator can run to authorize.

### 4. Human-Scale Timeout Rule
- The approval window must be $\ge 300\text{--}600$ seconds (not 60s).
- Silence is NEVER consent: If no operator response is received within the window, the action is marked **REJECTED** and queued for later review.
- A timeout must NEVER penalize or lock the agent permanently.

### 5. Standard Receipt Declaration
All batch production summaries must conclude with the standard verification line:
> **Status: DRAFT ONLY — none scheduled or published.**
