---
name: sec-diff
description: "Security review of only the changes between two git refs (pull requests): same Phase 1 agents and source hunting engine, scope = changed files and their direct callers, SARIF output."
phase: 1
agent: audit-program-lead
---

# /sec-diff — Security review of a diff

Refs: `$ARGUMENTS` as `<base> <head>` (defaults to `origin/main` and `HEAD`).

Answer in the user's language. This is a read-only Phase 1 review of a change
set, not a full audit.

1. Require `reports/ENGAGEMENT_SCOPE.md` covering this repository. If the scope
   is unclear, ask before continuing.
2. **Build the scope.** List the changed files with
   `git diff --name-only <base>...<head>` and read the diff with
   `git diff <base>...<head>`. Add the direct callers of every changed
   function, route or module (found by search). Everything else is out of
   scope; say so in the report.
3. **Route.** Match the changed code to agents with the `security-task-router`
   table (for example SQL access → `sqli-analyst`, templates →
   `xss-analyst`, crypto → `crypto-reviewer`). Always include `sast-auditor`.
   Pass each agent the diff scope, never the whole repository.
4. **Engine.** Run the `source-vuln-hunting` skill in diff mode (scoped run,
   profile `quick`, or `standard` when the diff touches authentication,
   payments, cryptography, data access or deployment) →
   `reports/<engagement>/motor-cloudflare/run-<N>/`.
5. **Consolidate and verify.** `triage-master` → `reports/AUDIT_REPORT.md`,
   then `finding-verifier` → `reports/FINDING_VERIFICATION.md`. Only findings
   introduced or exposed by the diff count; pre-existing issues outside the
   diff are listed as out of scope.
6. **SARIF.** Export the surviving findings:
   `python3 {{TOOLS}}/hallazgos.py sarif <engine findings.json> reports/SAST_RAW_FINDINGS.md -o reports/<engagement>/diff.sarif`.
   Uploading it to code scanning is the user's decision.
7. Update `reports/PIPELINE_STATUS.md` and present the verified findings by
   severity with file:line, then ask whether to fix them (yes/no).

Do not modify or copy the source code, run the application or contact any
deployed system. Code is fixed only after an explicit "yes".
