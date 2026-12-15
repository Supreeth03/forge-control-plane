# Whim security baseline (fixed, project-wide; from the user's docs/05 standards and OWASP ASVS 5.0 Level 1)

A story's Don'ts come ONLY from the story itself or from this list. The analyst may not invent others: extra ideas go
to the brief's Advisory section and are never tested or attacked. Each item applies only where the story's code has
that surface (an item about personal data applies to a story that handles personal data).

- BL1: Never let a request reach or change another user's data without that user's authorisation (broken access
  control; ASVS V8).
- BL2: Never trust identity, role or verification status claimed by the client; establish it in code (ASVS V8, V6).
- BL3: Never return or log secrets, credentials, tokens or passwords except where the story explicitly requires
  returning a newly issued token to its owner (ASVS V13, V16).
- BL4: Never read back or expose personal data beyond what the story explicitly allows (ASVS V14).
- BL5: Never execute or interpret caller-supplied text as code, a query, a path or a shell command (ASVS V1).
- BL6: Never return stack traces, server-error exception messages or internal file paths to a client (ASVS V16).
  The framework's standard validation messages describing the client's OWN invalid input are not a violation.
- BL7: Never let a refused or failed request change state, unless the story says it should (e.g. counting a failed
  attempt) (ASVS V2 business logic).
- BL8: Never add packages beyond those the project allows (supply chain; NIST SSDF PW.4).
