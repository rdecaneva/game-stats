# Game Stats documentation

Organised by the [Diátaxis](https://diataxis.fr/) framework.

## Tutorials
None. Game Stats is small enough that the how-to guides cover everything.

## How-to guides
- [How to run Game Stats](how-to/run-game-stats.md)
- [How to add a new game](how-to/add-a-game.md)
- [How to sign in with decanID](how-to/sign-in-with-decanid.md)
- [How to deploy behind the shared Decan Cloud ingress](how-to/deploy-behind-shared-ingress.md)

## Reference
- [Project layout and stack](reference/project-layout.md)

## Explanation
None yet. Domain terms and architecture decisions go in `CONTEXT.md` and `docs/adr/` when they are written (see [agents/domain.md](agents/domain.md)).

## Agent configuration
[`docs/agents/`](agents/) holds configuration read by AI agents via `CLAUDE.md` (issue tracker, triage labels, domain docs, dev server). It is not user documentation and is outside this structure.
