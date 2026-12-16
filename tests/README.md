# Tests

| Directory | Ownership |
| --- | --- |
| `modules/<module>/` | The matching `src/culsma_os/<module>/` contract |
| `integration/` | CLI, complete protocols, resident operation and cross-module execution |
| `architecture/` | Dependency boundaries, public text and test layout |
| `acceptance/` | Reproducible runners and runner tests |
| `support/<module>/` | Shared fixtures, fake ports and scenario harnesses; no collected test cases |
| `fixtures/<module>/` | Static input data |

Acceptance runners read their manifests from `tests/acceptance/manifests/`.
`tests/architecture/module-map.json` owns expected source components and paths. Internal diagram checks are separate.

Test cases do not import other test modules. Shared fixtures have explicit imports. `support/paths.py` owns the checkout root, so moving a test does not alter fixture discovery.

Run `python -m pytest tests/modules/program_manager -q` for an owning module, or `python -m pytest -q` for the full suite. Optional external backend requirements are explicit skips. Run acceptance locally; each runner writes fresh evidence to its selected output directory.

## Fast feedback and full workflows

### Choose tests from the change, not from a fixed time budget

Routine changes do not require the full suite. Start with the changed behavior's
own tests and its original failure case. Add the tests of actual callers when a
public contract changes. Directory ownership and execution-layer markers combine
to select a small, independently executable scope:

```sh
# Centrifuge decisions only
python -m pytest -q tests/modules/device_manager/instruments/centrifuge -m 'not integration and not protocol and not ui'
# The same feature's backend contracts, when execution wiring changes
python -m pytest -q tests/modules/device_manager/instruments/centrifuge -m 'integration and not protocol and not ui'
```

Use the following as starting points, then follow the changed interface's real
consumers; this is not an exhaustive dependency catalogue.

| Change | First scope | Expand when affected |
| --- | --- | --- |
| Run progress observation, source mapping or display | `modules/run_progress/` | Program Manager Console/evidence tests, normal execution persistence, public driver progress tests and Flutter progress widgets |
| Centrifuge balance and batching | `modules/device_manager/instruments/centrifuge/` | Shared `test_load_rounds.py`, `test_processing_pool.py`, scheduler batch tests when their contracts change |
| Incubator capacity and batching | `modules/device_manager/instruments/incubator/` | Shared rounds/pool tests and affected processing handoffs |
| Queue or resident control | `modules/program_manager/test_run_queue.py` | `integration/test_resident_host.py`, then console reconnect if the observable status contract changes |
| Checkpoints or recovery | `modules/program_manager/test_checkpoint*.py`, `modules/lifecycle_manager/run/` | Cold restart, original interrupted-run scenario and compatibility with saved state |
| Material registration | `modules/material_system/` | Affected scheduler/evidence contracts and the original transfer scenario |
| Driver contract or selection | `modules/driver_framework/` | Owning public driver tests plus affected OS/CLI consumers; verify standalone CLI when that entry is supported |
| UI behavior | Owning frontend widget/controller tests | Relevant browser/native interaction; unrelated backend changes do not require UI acceptance |

Shared startup/composition, dependencies, packaging, global state formats and
cross-cutting refactors justify broader regression. Release acceptance uses its
declared full scope. Scope is determined by the change's reach, not by whether
the previous command was fast. If reach is unclear, inspect callers and broaden
the relevant groups rather than assuming either one file or the entire suite.

Remove obvious redundant setup and oversized inputs used for a small decision.
Retain genuinely necessary integration and full-protocol work even when it takes
longer. There is no suite-wide maximum duration and no time-based deselection.
Operational timeouts still detect hangs; they are not performance targets.
Report selected scope, pass/fail/skip and unrun relevant acceptance explicitly.
Do not rerun an unchanged broad suite after a focused pass without a new reason.

Test a decision directly before using a complete experiment to test it. For
example, queue ordering and control idempotency use small SQLite records in
`modules/program_manager/test_run_queue.py`, with no compiler or resident.
Short backend scenarios in `integration/test_resident_host.py` and
`integration/test_console_resident.py` check dispatch order, persistence, cold
restart and reconnect using two transfers and controlled device ports. They do
not open the desktop App. Keep complete PCR and bead runs as separate acceptance.

```sh
# Direct queue decisions
python -m pytest -q tests/modules/program_manager/test_run_queue.py
# Short backend boundary checks, excluding subprocess simulator startup
python -m pytest -q tests/integration/test_resident_host.py tests/integration/test_console_resident.py -m 'not protocol and not ui' -k 'not official_simulator_resident_cli'
# Direct logic, mapping, repositories and architecture; no host/process/service startup
python -m pytest -q -m 'not integration and not protocol and not ui'
# Backend integration, including official simulators and CLI process boundaries
python -m pytest -q -m 'integration and not protocol and not ui'
# Both groups together, when the change crosses their boundaries
python -m pytest -q -m 'not protocol and not ui'
# Full experimental workflows, including whole-plate and recovery acceptance
python -m pytest -q -m protocol
# Actual browser interaction, with its documented dependencies installed
python -m pytest -q -m ui
# Everything collected by pytest; markers do not change the default selection
python -m pytest -q
```

`protocol` marks complete PCR, magnetic/flex buffer exchange, mixed resident
workflows, 96-well execution, and the full-PCR reconnect/configuration cases.
Whole-plate tests live in `integration/test_multichannel_plate.py`; their twelve
waves, final material state and crash-recovery assertions remain intact.
`ui` marks real browser tests, not every test whose filename contains `console`.
Flutter widget and native App tests retain their separate commands below.
Directory ownership and execution layer are independent. `modules/<owner>` may
contain explicitly marked integration contracts alongside direct tests. Every
case under `integration/` receives the integration marker automatically.
`tests/support/layers.py` prevents unmarked tests from opening a complete OS,
an already imported Opentrons simulator, a subprocess or a listening socket.
A violation fails immediately: either test the decision directly, or explicitly
classify the test if that boundary is the subject of its assertions. Do not mark
a test merely to conceal a logic failure. Each test still gets fresh state.

Fixture `prepare(...)` methods compile their small inputs and write configuration
without opening an application. `build(...)` adds the host only for integration.
CLI tests use `prepare(...)`, so they no longer start an unused simulator before
starting the subprocess they actually test. Invalid material volume and unknown
magnetic fraction tests exercise their decisions directly; device-command and
recovery contracts remain separately covered.

The native Hamilton layout is an optional site fixture. Without
`CULSMA_OS_TEST_HAMILTON_LAYOUT`, native-import cases explicitly skip; a configured
but nonexistent path fails. These skips must not be reported as native acceptance.
Pure logic should be milliseconds per case; independent integration groups may
take minutes. Unfiltered pytest retains all cases, with no default exclusions.

For instrumented simulator runs, use:

```sh
CULSMA_OS_TEST_TIMEOUT_MULTIPLIER=3 python -m pytest -q --cov=culsma_os --cov-branch --cov-context=test
```

This changes test polling budgets only; production deadlines and outcome assertions stay unchanged. Execution coverage alone does not prove assertion quality. Historical validation snapshots are maintained outside the public source tree.

For Hamilton native layout import acceptance, point `CULSMA_OS_TEST_HAMILTON_LAYOUT` at the Test32 revision 2 station layout. The private layout stays outside the distribution. Transfer fixtures live in `tests/fixtures/driver_framework/hamilton/`; the installed driver supplies labware geometry.
A default installed simulator profile skips Hamilton-dependent cases explicitly;
release reports distinguish those skips from separately verified Hamilton integration.

The polling multiplier applies to both in-process and CLI resident harnesses. It does not shorten protocol timings or relax result assertions.

## Full regression coverage

A complete test report must separate these entry points:

- OS: `python -m pytest -q -ra` with both driver source trees or intended driver
  distributions available. Review every skip; a default simulator environment
  does not exercise all integrations.
- Public drivers: run `python -m pytest -q -ra` in each driver repository. Include
  the independent Opentrons CLI tests even when OS is also installed.
- Flutter widgets and goldens: `fvm flutter test --no-pub` from `frontend/console`.
- Browser and MCP integration: supply `CULSMA_OS_BROWSER_MODULES` (the directory
  containing Playwright, pngjs and pixelmatch), `CULSMA_OS_CHROME`, and
  `CULSMA_OS_MCP_SDK_PATH`, then run the integration suite. Run remote-access
  tests with the isolated MCP dependencies on the Python path; do not overwrite
  incompatible simulator dependencies in a shared environment.
- Native macOS integration is **not** included by the widget command. The owners
  are `tools/test_desktop.py --with-hamilton`, `tools/test_native_shell.py`,
  `tools/test_native_editor.py`, `tools/test_native_files.py`,
  `tools/test_native_operations.py`, `tools/test_native_settings.py`, and
  `tools/test_native_accessibility.py`. Set `CULSMA_OS_FLUTTER` to the pinned
  Flutter executable and provide the same optional fixtures/dependencies.

These acceptance runners use isolated stations and simulators or explicit test
backends. They do not establish physical-device acceptance. Keep full-suite,
optional-suite and native-runner results distinct in the report.

### Reproducing the optional integration tests

The simulator pins jsonschema 4.17.3. The MCP client needs the newer validator
that accepts `registry`. Add the isolated SDK directory **before Python starts**
for tests that import MCP directly. Keep simulator tests in their own process.

```sh
PYTHONPATH="$CULSMA_OS_MCP_SDK_PATH${PYTHONPATH:+:$PYTHONPATH}" \
  python -m pytest -q tests/modules/remote_access tests/integration/test_workspace_manual_update.py
```

The macOS browser references use overlay scrollbars. When a mouse is connected,
macOS can reserve 15 pixels for a persistent scrollbar. To reproduce the reference
viewport without changing system preferences, point `CULSMA_OS_CHROME` to an
executable launcher with these contents and set the Chrome path for your host.

```sh
#!/bin/sh
exec "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" -AppleShowScrollBars WhenScrolling "$@"
```
