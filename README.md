<p align="center">
  <img src="assets/culsma-os-wordmark.png" alt="CulsmaOS" width="720">
</p>

Developer design is maintained in the [Culsma design workspace](../culsma-design/architecture/automation/README.md); repository documentation describes use and validation of this package.

**An operating-system framework for executing laboratory protocols.**

[Culsma](https://culsma.dev/) defines the experiment. culsmaOS schedules its
execution on instruments through external plugins, manages laboratory
resources, and keeps material state tied to device evidence. Uncertain execution
outcomes remain explicit and block further execution of the affected run.

[Install](#installation) · [Run an example](#quick-start) · [Example protocols](#example-protocols) · [Architecture](#architecture)

**CulsmaOS 0.2.4rc8 candidate** · macOS desktop · Python 3.11–3.12 CLI · [Apache-2.0](LICENSE) · [Archived 0.1.1 DOI](https://doi.org/10.5281/zenodo.23467661)

## Architecture

[![culsmaOS architecture: independent Culsma language, System services and registered state, shared runtime management, capability interfaces and external instrument plugins. Measurement is reserved.](diagrams/readme-overview.svg)](diagrams/readme-overview.svg)

Green arrows highlight the Transfer path. Shared runtime management serves all
functional units. Measurement remains reserved.

This public diagram is an exported overview. Its maintained
[PlantUML source](../culsma-design/architecture/automation/os-overview.puml) lives in the design workspace.

[Architecture overview](diagrams/readme-overview.svg) · [Implementation map](../culsma-design/architecture/automation/os-implementation.md)

## Design principles

- **Semantics before execution.** The Culsma language owns experiment semantics,
  type checking and material rules. The OS coordinates device execution against
  those semantics and the program's requirements.
- **State backed by evidence.** Proposed material changes and device execution
  evidence are recorded separately. Completing a device action does not establish
  a measured experimental result.
- **Uncertainty is explicit.** An unknown outcome is not treated as success,
  failure or proof that nothing happened. Unresolved recorded actions are not
  automatically redispatched, and their proposed material changes remain uncommitted.
- **System-level enforcement.** The OS enforces resource exclusion, reservations
  and dispatch control within the managed station, independently of whether the
  caller is a person, a script or an AI agent.

## What it does

- **Run complete protocols:** execute once or submit programs to a resident station queue.
- **Manage resources across programs:** track plate positions, tips and resource reservations.
- **Inspect execution:** review results, device evidence and unresolved outcomes.

The desktop application supports one station with one worker, a native console and
shared MCP operations for experiment files, execution and station configuration.
Its main execution path is validated with the official Opentrons simulator;
physical instrument operation is not yet accepted. culsmaOS runs as a Python
application on the host computer.

## Installation

This branch targets the **0.2.4rc8 local candidate**. Use the
[candidate instructions](#local-candidate) with its matching wheels.
The 0.2.3 downloads and commands below belong to the 0.2.3 tag.

### Mac desktop app

Download [CulsmaOS 0.2.3 for Apple Silicon](https://github.com/culsma/culsmaOS/releases/download/0.2.3/culsmaOS-0.2.3-macOS-arm64.dmg), drag **CulsmaOS.app** into **Applications**, and open it. Requires macOS 15 or later. The app includes its runtime, the official Opentrons simulator and an isolated MCP bridge. Open **Files → Experiments → Transfer → transfer.culs** to try the bundled example. See the [0.2.3 installation and MCP guide](https://github.com/culsma/culsmaOS/blob/0.2.3/docs/mac-preview.md) for first launch and upgrades.

### Command-line installation (0.2.3)

Use **Python 3.11 or 3.12**. The commands below use a macOS/Linux shell;
installed-package validation has been performed on macOS. The resident service
requires Unix-domain sockets.

Install the [OS wheel](https://github.com/culsma/culsmaOS/releases/tag/0.2.3) with Culsma 1.0.11 and the independently published Opentrons simulator driver.

```sh
git clone https://github.com/culsma/culsmaOS.git
cd culsmaOS
git checkout 0.2.3
python3.11 -m venv .venv
. .venv/bin/activate
```

Install the OS with its simulator profile:

```sh
python -m pip install --constraint requirements/preview-constraints.txt \
  --requirement requirements/release-downloads.txt \
  'culsma-os[simulator] @ https://github.com/culsma/culsmaOS/releases/download/0.2.3/culsma_os-0.2.3-py3-none-any.whl'
python -m pip check
culsma-os --help
```

For a Hamilton station, install the same OS wheel with the `hamilton` extra.
The Windows product build uses this same pinned public wheel.

```sh
python -m pip install 'culsma-os[hamilton] @ https://github.com/culsma/culsmaOS/releases/download/0.2.3/culsma_os-0.2.3-py3-none-any.whl'
```

Use `python3.12` in place of `python3.11` if needed. Run the examples below from
this checkout with the virtual environment activated. No physical robot is
required.

### Local candidate

Use Python 3.11 or 3.12 in a fresh environment. Set `WHEELS` to the directory
containing the four wheels for the [current release](tools/distribution/release.json).
From this checkout, verify the set and install the simulator profile.

```sh
python tools/check_release.py --wheels "$WHEELS"
python -m pip install -c requirements/preview-constraints.txt \
  "$WHEELS/culsma-1.0.13rc1-py3-none-any.whl" \
  "$WHEELS/culsma_opentrons_simulator-0.1.1rc4-py3-none-any.whl" \
  "$WHEELS/culsma_os-0.2.4rc8-py3-none-any.whl[simulator]"
python -m pip check
culsma-os --help
```

For Hamilton, use a separate environment.

```sh
python -m pip install "$WHEELS/culsma-1.0.13rc1-py3-none-any.whl" \
  "$WHEELS/culsma_driver_hamilton-0.1.4rc2-py3-none-any.whl" \
  "$WHEELS/culsma_os-0.2.4rc8-py3-none-any.whl[hamilton]"
python -m pip check
```

The matching drivers are Opentrons simulator 0.1.1rc4 and Hamilton 0.1.4rc2.
Install the MCP bridge separately from the simulator. The new review UI
requires a complete desktop upgrade. See the [Mac candidate guide](docs/mac-desktop.md),
[build checks](docs/development.md#build-checks)
and [component updates](docs/software-updates.md).

## Quick start

The bundled [transfer example](examples/transfer/transfer.culs) starts with 200 µL
of buffer and moves 50 µL twice into a second tube:

```text
let source = tube(capacity = 2000uL, load = [
    content(kind = ContentKind.FORMULATION, type = ContentType.BUFFER, code = "BUFFER"):200uL
]);
let destination = tube(capacity = 2000uL);
let alias = source;
destination << [alias:50uL];
destination << [source:0.05mL];
```

Run it with the supplied [OT-2 deck configuration](examples/transfer/deck.json):

```sh
export CULSMA_OS_STATION_ROOT="$PWD/run-artifacts/stations"
culsma-os run examples/transfer/transfer.culs \
  --station-id quickstart \
  --host-db run-artifacts/quickstart/os.sqlite3 \
  --driver-config examples/transfer/deck.json \
  --artifacts-dir run-artifacts/quickstart
```

To use the language CLI with OS execution, select
`culsma run ... --driver os-opentrons-simulator`. The independent driver uses
`--driver opentrons-simulator`; its execution does not create an OS run database.
See [execution-provider selection](docs/development.md#explicit-standalone-and-os-program-executors).

In simulation, messages such as `robot_settings.json not found. Loading defaults`
and `Deck calibration not found` are expected when local settings are absent;
they do not by themselves indicate a failed run.

Expected saved result (the terminal summary is not a per-container inventory):

| Item | Simulated outcome |
| --- | --- |
| OS run status | `completed` |
| Source tube | 100 µL remaining |
| Destination tube | 100 µL received |

The terminal's `materials` section shows 100 µL used from the source; it does
not list the destination's final volume. In `run-artifacts/quickstart/`,
`run.json` records both tubes under `state.artifacts.material_state.containers`.
`result.json` contains the OS outcome, and `os.sqlite3` stores the run and checkpoints.

For another independent simulation, choose a new station ID and output directory.
Reusing a station preserves recorded tip usage and other station resources.

## Run a resident station

`run` executes once and exits. Use `serve` to keep a station running and accept
program submissions.

```sh
# Terminal 1: keep the host running.
culsma-os serve --station-id transfer-service \
  --socket /tmp/culsma-os.sock \
  --host-db run-artifacts/service/os.sqlite3 \
  --driver-config examples/transfer/deck.json \
  --artifacts-dir run-artifacts/service
```

In a second terminal, activate the same virtual environment and run from the
same checkout. Check readiness before submitting:

```sh
culsma-os host-status --socket /tmp/culsma-os.sock
```

Wait until the response contains `"status": "ready"`. Startup can take a few
seconds; repeat this check if initialization is still in progress. An early
submission returns `HOST_NOT_READY` and must be submitted again after readiness.

```sh
culsma-os submit examples/transfer/transfer.culs --socket /tmp/culsma-os.sock
culsma-os runs --socket /tmp/culsma-os.sock
culsma-os device-status --socket /tmp/culsma-os.sock
```

Submission returns a run ID; use `runs` to check completion before stopping the
host:

```sh
culsma-os host-stop --socket /tmp/culsma-os.sock
```

`device-status` shows recorded device state. `run` does not automatically
connect to a resident host. See `culsma-os --help` for status, pause, resume and
cancel commands.

## Example protocols

| Example | What it exercises |
| --- | --- |
| [Liquid transfer](examples/transfer/transfer.culs) | Two tubes, typed material and unit conversion |
| [PCR simulator fixture](examples/pcr-benchmark/protocol.simulation.culs) · [Original](examples/pcr-benchmark/protocol.culs) · [Flow](examples/pcr-benchmark/flow.svg) | The simulator fixture declares the product as a well to match the demo deck. The original declares a tube. |
| [Magnetic bead program](examples/magnetic-buffer-exchange/protocol.culs) · [Flow](examples/magnetic-buffer-exchange/flow.svg) | Initial capture and two static washes; OT-2 and Flex profiles |
| [Shared resident station](docs/development.md#resident-acceptance) | Commands for separate PCR and bead programs using the same station resources |

Run these from the same checkout and activated environment as Quick start.
Each example below uses its own station and output directory:

```sh
# PCR on the OT-2 simulator
culsma-os run examples/pcr-benchmark/protocol.simulation.culs \
  --station-id pcr-demo \
  --host-db run-artifacts/pcr/os.sqlite3 \
  --driver-config examples/pcr-benchmark/deck.json \
  --artifacts-dir run-artifacts/pcr

# Magnetic bead buffer exchange on the OT-2 simulator
culsma-os run examples/magnetic-buffer-exchange/protocol.culs \
  --station-id beads-demo \
  --host-db run-artifacts/beads/os.sqlite3 \
  --driver-config examples/magnetic-buffer-exchange/deck.json \
  --artifacts-dir run-artifacts/beads

# The same bead program with Flex plate movement
culsma-os run examples/magnetic-buffer-exchange/protocol.culs \
  --station-id beads-flex-demo \
  --host-db run-artifacts/beads-flex/os.sqlite3 \
  --driver-config examples/magnetic-buffer-exchange/deck-flex.json \
  --artifacts-dir run-artifacts/beads-flex
```

## Scope and documentation

Transfer, temperature control, shaking, magnetic separation and plate movement
are integrated for restricted device profiles. Plate centrifugation is validated
through third-party protocol simulation. The [capability map](docs/reference/instrument-capability-map.json)
records that simulator coverage; it is not the complete capability contract of every installed driver.

The desktop application does not support parallel execution, general manual reconciliation or
measurement/readout integration. Material quantities are modeled; device action
completion does not establish a measured biological result. Hamilton provides
explicit simulation and physical execution implementations. Compatibility and
physical commissioning remain specific to the installed driver, station,
method and recorded result; simulator acceptance does not qualify every device.

- [Architecture and implementation map](../culsma-design/architecture/automation/os-implementation.md)
- [Development and acceptance](docs/development.md) · [Test organization](tests/README.md)
- [Station console (development checkout)](docs/development.md#station-console-development-checkout)
- [Release notes](CHANGELOG.md) · [Current release pins](tools/distribution/release.json)

## How to cite

Cite the software version used for your work. Version **0.1.1** is archived at
[10.5281/zenodo.23467661](https://doi.org/10.5281/zenodo.23467661).
Author and version metadata are provided in [CITATION.cff](CITATION.cff).

## License

culsmaOS is licensed under [Apache-2.0](LICENSE). External plugins and vendor
packages have their own licenses.

### Component updates

The internal MCP/CLI update channel can stage and select OS Python code and driver wheels independently of the native App. Selection activates on a fresh application start. Existing installations first need a product build containing the startup loader. See [component updates](docs/software-updates.md).
