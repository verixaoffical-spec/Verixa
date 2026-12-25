# Verixa: rules for Claude

Verixa is a startup product. Project rules, stack and session protocol: `.kiro/steering/project.md` (also `security.md`, `conventions.md`).
Hardening work (32 items, phase by phase): read `docs/HARDENING_PLAN.md` first in every session.

## Design tools: one job each
| Tool | Use it for | Do not use it for |
|---|---|---|
| Hallmark (`/hallmark`) | Layout direction before building a page; `hallmark audit` on existing pages | Changing brand colours or removing views |
| Verixa's own components (`frontend/src/shared`, `frontend/src/dashboard`) | Default source for app components: tables, forms, dialogs, cards | |
| 21st.dev (MCP) | A component Verixa does not have, mostly on the landing page | Replacing something Verixa already has |
| Hairline (`/hairline-create`) | Illustrations for empty states, landing page and onboarding | Normal small icons, data charts |
| Unslop (`/unslop`) | Final pass on every changed screen | Backend code |

Astryx is not used: it needs React 19, Verixa is on React 18 (decided 2026-12-25). Do not install it or upgrade React without asking.

**If they disagree, this order wins:** the user's instructions, the Verixa brand (purple, our own logo), accessibility, Verixa's own
components, then the other tools. Purple is the real brand colour, not an "AI look": keep it, use it with purpose, no generic purple gradients.

Never invent metrics, reviews or customer names. Never delete or merge a view without asking.

The skills are not in git. After a fresh clone:
```
npx skills add lucasmarkes/hairline --agent claude-code
npx skills add nutlope/hallmark --agent claude-code
claude plugin marketplace add heydamir/unslop
claude plugin install unslop@heydamir
npx -y @21st-dev/cli@latest setup        # opens a browser sign-in
```
