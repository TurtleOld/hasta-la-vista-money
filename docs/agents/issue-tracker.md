# Issue tracker: GitHub Issues

Issues and specs for this repo live in **GitHub Issues** (`TurtleOld/hasta-la-vista-money`), accessed via the `gh` CLI.

## Conventions

- **Spec / parent issue**: one GitHub issue containing the feature spec (labeled `ready-for-agent` when ready).
- **Implementation tickets**: one GitHub issue per vertical slice, created in dependency order (blockers first), linked to the parent issue (via GitHub sub-issues when available, or a `## Parent` reference in the body) and labeled per `docs/agents/triage-labels.md` (typically `ready-for-agent`).
- **Blocking edges**: use GitHub native blocking relationships when available, or list blocking issue numbers (`#123`) under `## Blocked by` in the issue body.
- **Comments**: discussion and progress updates live as comments on the GitHub issue.

## When a skill says "publish to the issue tracker"

Create a GitHub issue with `gh issue create --title "..." --body "..." --label "..."` (passing the body via `--body-file -` for multiline markdown).

## When a skill says "fetch the relevant ticket"

Read the issue and its comments with `gh issue view <number> --comments`.

## Wayfinding operations

Used by `/wayfinder`. The **map** is a GitHub issue (`wayfinder:map`) with child issues per ticket.

- **Map**: GitHub issue labeled `wayfinder:map` (the Notes / Decisions-so-far / Fog body).
- **Child ticket**: GitHub issue labeled `wayfinder:research`, `wayfinder:prototype`, `wayfinder:grilling`, or `wayfinder:task`, linked as a sub-issue of the map.
- **Blocking**: native blocking link or `Blocked by: #NN, #NN` in the issue body. A ticket is unblocked when every blocking issue is closed.
- **Frontier**: open child issues that are unblocked and unassigned; lowest issue number wins.
- **Claim**: assign the issue (`gh issue edit <number> --add-assignee @me`) or comment claiming it before starting work.
- **Resolve**: comment the answer, close the issue (`gh issue close <number>`), and update the map's Decisions-so-far section with a `#<number>` pointer.
