---
name: whim-story-ready
description: Check whether a Jira story is ready to build and rewrite it in Whim's template (goal, acceptance criteria, non-functional requirements, interfaces). Use when asked to refine, check or improve a story, ticket or epic before development.
---
# Is this story ready?

Fill the template in `.whim/JIRA_TEMPLATE.md` from the story, then check:

1. **Goal and value** are clear (who, what, why).
2. **Acceptance criteria** are testable, with at least one negative and one edge case.
3. **Non-functional requirements** are stated where they matter: security and privacy (data involved, who may see
   what), performance budget, failure behaviour, compliance, what must and must never be logged.
4. **Interfaces** (APIs, events, systems) and **out of scope** are explicit.
5. **Ambiguities:** imagine three developers building it. Wherever they would produce different observable
   behaviour, write a question and the assumption you recommend.

Reply with: verdict (ready / ready with assumptions / needs answers), the missing fields, the questions with
recommended assumptions, and the improved story in the template. Do not invent requirements the product owner did
not ask for; list good ideas separately as suggestions.
