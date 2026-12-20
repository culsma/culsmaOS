# Culsma OS / driver documentation

Before architecture or behavior changes, read
`/Users/yangchen/CulsmaProjects/culsma-design/architecture/automation/README.md`
and its `behavior-contract.md`, then the relevant current topic and source.
Maintain all design documents in that workspace. Keep operation instructions,
tests and execution evidence with this repository. Historical archive text and
old task-specific scope are not current product requirements.

## Naming

Follow `culsma-design/architecture/naming.md`. Use nouns for classes and verbs
for methods. Distinguish reads, calculations and writes. Read names at the call
site. Prefer two words, add a third for clarity and review longer names.
Preserve domain terms and public contracts.

## Change-scoped testing

Follow `tests/README.md` when choosing verification. Routine edits run the owning
behavior tests and original failure case; add actual interface consumers and
recovery/CLI/UI checks when affected. Full regression is for broad changes or
release acceptance, not every edit. Remove unnecessary whole-host setup from
direct tests, but do not impose an absolute suite time budget, weaken assertions,
or skip necessary integration to meet a duration. Report the scope actually run.

Do not promote sample identities, simulation-only task authorization or temporary
implementation gaps into permanent product restrictions. For a new binding or
rejection, state its evidence and scope and test a legal variation that must still
work. Execution mode, permission, instrument capability and verification status
are separate concerns. Update the owning current contract and retire conflicting
text when behavior changes; do not merely append a contradictory paragraph.
