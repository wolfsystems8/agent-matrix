---
name: sec-audit
description: "Runs Phase 1 (SSDLC) on the repository: threat model, Cloudflare source hunting engine, SAST, CVSS triage and independent finding verification."
phase: 1
agent: audit-program-lead
---

# /sec-audit — Static analysis and threat model

Target: `$ARGUMENTS` (defaults to the current repository).

Follow the `security-audit-pipeline` skill limited to **Phase 0 and Phase 1**,
answering in the user's language:

1. Create `reports/ENGAGEMENT_SCOPE.md` if it does not exist. If the scope is
   unclear, ask before continuing.
2. Delegate to `threat-modeler` → `reports/THREAT_MODEL.md`.
3. Run the `source-vuln-hunting` skill in full audit mode (vendored Cloudflare
   engine, source-only) → `reports/<engagement>/motor-cloudflare/run-<N>/`
   with both validators passing. For a high-risk target run two independent
   passes and merge them with `python3 {{TOOLS}}/hallazgos.py unir`.
4. Delegate to `sast-auditor` → `reports/SAST_RAW_FINDINGS.md`.
5. Delegate to `triage-master` → `reports/AUDIT_REPORT.md` with CVSS v3.1.
6. Delegate to `finding-verifier` → `reports/FINDING_VERIFICATION.md`; then
   `triage-master` applies the verdicts.
7. Update `reports/PIPELINE_STATUS.md`.

Do not modify source code. Do not run dynamic tests. When done, present the
count by severity and the top 5 verified findings (plus the `needs validation`
ones for Phase 2), then **stop** and ask for approval for Phase 2.
