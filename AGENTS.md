# Agent notes

Kept short on purpose: what an agent cannot find out by itself. The README describes the software.

## Central documentation (project central)

This project is registered as `schulportal` in Andreas' central documentation repository (private; `~/.project-central.json` on his computers says where it is); `.project-central.json` in this folder names the entry. `projects/schulportal/` there holds the documents every project has in the same shape (purpose, requirements, decisions, tests), and `standards/` the shared engineering standards. Before changing code, read `projects/schulportal/PROJECT.md`: intent, what must never happen, what an agent may change. Where this file and the shared standards differ, this file wins in this repository until the difference is recorded there as a decision. After a change, update the affected documents under `projects/schulportal/`. Check locally before every push: `pytest`.

## Hard limits

- Do not add CI workflows without Andreas' agreement.
