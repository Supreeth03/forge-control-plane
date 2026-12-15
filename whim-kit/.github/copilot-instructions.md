# Engineering standards (read by every Copilot surface in this repository)

Code here must be **correct, secure, simple and clean**, in that order of priority.

- **Correct:** build exactly what the story's brief (`.whim/briefs/<ID>.md`) asks; earlier briefs stay valid.
  Every behaviour has a test. Never special-case a test or weaken one to make it pass.
- **Secure:** validate input at the boundary; decide authorisation in code, never by trusting what a client
  claims; never put secrets, tokens or personal data in responses or logs beyond what the brief allows; fail
  closed; no stack traces to clients; no new dependencies beyond those the project allows.
- **Simple:** the smallest design that fully meets the brief. Small functions with one job, clear names, no dead
  code, no duplicated logic, no speculative abstractions or configuration.
- **Clean and commented:** a short docstring per module and public function; comments explain WHY (intent,
  business rules, edge cases), not what the line does. Keep formatting consistent with the existing code.

Whim owns `tests/acceptance/` and `.whim/`: do not edit them by hand (except `.whim/progress.md`).
Run the tests with `python .whim/whim.py test`.
