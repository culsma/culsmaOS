# Changelog

## 0.2.4rc8 — Local candidate

- Pair with Culsma 1.0.13rc1, Hamilton 0.1.4rc2 and Opentrons simulator 0.1.1rc4. Check package versions, desktop pins and wheel hashes against the current release manifest.
- Report each unsupported requirement in preparation with the source location, device, mode and reason. Preview workstation supplies and account for returned tips.
- Separate language checkpoints from OS run control. Use a layout-compatible offline regression fixture while retaining the original benchmark.
- Ship native review changes through a complete desktop build. Installed-product, Windows and remote upgrade acceptance are still pending.

## 0.2.4rc7 — Internal pre-release

- Use the system layout for automatic and explicit placement, program previews and preflight. Ignore retired Hamilton device bindings while preserving program-specific workspace profiles.
- Use Hamilton 0.1.4rc1 and Opentrons simulator 0.1.1rc3 from the local wheel set. Verify desktop builds against the selected driver artifacts.
- Check the OS wheel for missing and obsolete runtime files.

## 0.2.4rc6 — Internal component pre-release, 2026-12-14

- Keep current system state in one database. Separate physical and virtual inventory and retain manual updates across runs.
- Read the selected system in preflight and project consumption without changing stored state.
- Route driver diagnostics through the shared catalog. Keep configuration corrections available after an execution fault.
- Pin the Hamilton extra to 0.1.3rc7. Use the public driver checkout for maintenance builds.
- This release updates Python components. Native console changes require a matching desktop build.

## 0.2.4rc4 — Internal Windows pre-release, 2026-12-07

- Stage, verify, select and roll back Python component updates through MCP or CLI; activate them on application restart without reinstalling the desktop bundle.
- Carry source material types through transfer and mixing plans so drivers can select the appropriate liquid method.
- Include the component loader in both product launchers. This Windows build retains Hamilton 0.1.3rc4 as its baseline; Hamilton 0.1.3rc5 is installed separately to verify the update channel.

## 0.2.4rc3 — Internal pre-release, 2026-12-03

- Bind logical batch members to compatible column positions and preserve explicit loading bindings and dependencies.
- Bundle Hamilton 0.1.3rc3 with multi-channel transfer, mixing, pooling, sparse masks, retained magnetic access and per-channel receipts. Share HSL monitoring result parsing to avoid VENUS stack overflow in larger methods.
- Ship the eight-channel local simulation configuration and a normal CULS multichannel example with the Mac app. Preserve existing user configuration; apply the new defaults explicitly when upgrading.
- Bundle Opentrons 0.1.1rc1 with the module scheduling and progress interfaces required by this OS.
- Bundle the published Culsma 1.0.12rc1 runtime in both isolated package environments. Include current run progress and finished-window folding updates.
- Capture file dependencies from both current includes and older parser import declarations, so installed program snapshots retain their complete source closure.

## 0.2.3 — 2026-11-27

- Install the Opentrons simulator from its public driver release alongside Culsma 1.0.11. The Hamilton installation extra and Windows product builder use the SHA-256-pinned public Hamilton driver 0.1.2.
- Review highlighted loading positions and confirm a prepared run through MCP. Track cancellation and outstanding device cleanup before releasing the workstation.
- Preserve the expanded layout editor after saving, and keep loading highlights visible in desktop and narrow browser views.
- Include the browser acceptance fixtures and Windows build inputs in the source archive. Ship the Apple Silicon desktop application as a DMG alongside the OS wheel and source distribution.

## 0.2.1 — Internal Windows validation

- Save and apply the workstation execution mode from System Settings or MCP. The OS selects the implementation and preserves the configured device inventory across mode changes.
- Route supported Hamilton module commands and receipts through the selected simulation or physical implementation, without automatic fallback.
- Read and write labware movement state in the same mode-specific store.

## 0.2.0 — 2026-11-09

- Check proposed experiment loading against the same instrument preparation policies used by execution. App and MCP retain the proposed layout and identify unsupported steps before creating a run.
- Discover instrument operations from driver capabilities through shared Device Manager contracts. Distinguish missing drivers, missing device instances, disconnected devices and unsupported labware without vendor-specific OS switches.
- Support explicit separation contexts, retained magnetic access and volume-resolved centrifuge fraction transfers. Preserve the source container when removing supernatant and validate transfer environment requirements separately from centrifuge conditions.
- Resolve generic containers and processing requirements against the current workstation. Reuse instrument construction for preview and execution.
- Expose workflow simulation separately from device simulation, with explicit evidence boundaries. The optional Hamilton driver has completed one adapted whole-blood branch in accelerated remote VENUS simulation; this does not establish physical instrument or scientific acceptance.
- Improve loading review, readable run results and settings navigation. Allow reopening the advanced layout editor with unsaved edits and preserve the exit guard.
- Use the macOS Skia renderer to avoid corrupted small deck labels in the pinned Flutter build.

- Bundle the published Culsma 1.0.10 language wheel and a committed simulator adapter with matching dependency constraints. Pin every desktop dependency by version and SHA-256.

## 0.2.0rc1 — Mac desktop test release

- Add the native desktop, experiment file browser/editor, loading review and user-facing results.
- Share file, experiment and configuration use cases with 43 authorized MCP tools.
- Synchronize external configuration changes while preserving unsaved human edits.
- Bundle a relocatable Python runtime, official Opentrons simulator and isolated MCP packages in a macOS arm64 DMG.
- Preserve experiment files, durable execution records and explicit unknown outcomes.
- Validate the installed product locally; physical instruments and Windows packaging remain outside this release.

## 0.1.1 — Public experimental preview

- Redact local filesystem paths from published evidence and repository history.
- Add an introductory README, functional architecture overview and copyable simulator examples.
- Separate build/test manifests from documentation and organize references, contracts and preparation records.
- Keep a compact public architecture overview; detailed design and diagram checks move to an independent internal workspace.
- Document resident readiness, simulator defaults and saved material results.
- Add software citation metadata and contributor, security and dependency notices.
- Publish compatible installation artifacts together with the OS release.
- Preserve the 0.1.0 runtime behavior; this release prepares distribution and documentation.

## 0.1.0 — First source preview

License: Apache-2.0.

- Run independent Culsma programs through one-shot CLI execution or a resident, persistent FIFO queue.
- Coordinate external device plugins, whole-run resource reservations, station placement and consumable usage.
- Preserve execution intent, device evidence, material registration and recovery checkpoints; retain isolation for unknown effects.
- Validate restricted transfer, thermal, shaking, magnetic and plate-motion profiles with the official Opentrons simulator; centrifuge protocol simulation is optional and third-party.
- Include complete PCR and reduced bead-buffer-exchange examples, architecture diagrams and local validation tools.

Experimental scope: one station, one worker and fixed configuration. GUI, scientific readout, shared physical reagent inventory and real-instrument acceptance are outside this preview. Compatible language/plugin snapshots are distributed separately; PyPI publication is deferred. The cancelled cloud test run is not passing acceptance evidence. No GitHub Actions workflows are included.
