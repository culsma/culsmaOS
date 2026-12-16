# CulsmaOS 0.2.4rc5 for Mac

Apple Silicon Mac, macOS 15 or later. This application runs the official
Opentrons simulator locally. It does not connect to physical instruments.
Python, the simulator and an isolated MCP bridge are included; no developer tools
or separate Python installation are needed.

## Install and try

1. Download the `.dmg` from the [Mac pre-release](https://github.com/culsma/culsmaOS/releases/tag/internal-0.2.4rc5).
2. Open it and drag **CulsmaOS.app** into **Applications**. Eject the disk image.
3. Open **CulsmaOS**. The app is ad-hoc signed, not Apple notarized.
   If macOS blocks it, review **System Settings → Privacy & Security → Open Anyway**.
4. Open **Files → Experiments → Transfer → transfer.culs**. Double-click the file,
   review the preparation, and choose the simulation action shown by the console.
5. A completed transfer leaves 100 µL in each tube. Results are calculated from
   simulated execution; no physical device is operated.

The app creates `~/CulsmaOS/projects` and `~/CulsmaOS/results`.
Configuration and logs are under `~/Library/Application Support/culsmaOS/desktop`.
Upgrades reuse the earlier workspace and settings directories when present. Quit the old desktop and stop its resident before opening the new app. Update any existing MCP client command to the new application path.
Closing the UI leaves its local resident running so that MCP can still inspect it.

## Component updates

This version includes the component-update loader. Users of 0.2.4rc3 or earlier
must replace the App once to obtain it. Afterward, compatible Hamilton/Opentrons
driver, Culsma language and OS Python updates can be installed through the connected
MCP client without replacing the App. Finish active work, stop the resident, quit
and restart the App, then reconnect MCP to activate the selected update.

Updates are explicitly requested; there is no automatic background download.
Native UI, Python runtime and new external runtime dependencies still require a
complete App upgrade. See [component updates](software-updates.md) for staging,
activation, version checks and rollback. Existing experiment files and history
are preserved.

## Hamilton local simulation

The app includes Hamilton 0.1.3rc6, complete local workstation defaults, E2/E4
plate mappings, thermal holding, magnetic separation and eight independent simulated
channels. Compatible group transfers use multiple channels. The driver handles
individual handoffs when the installed local modules require them. Select `hamilton-local`
with the workstation selection procedure below and restart the app. A new user
gets the complete configuration automatically.

For an existing Hamilton station, quit the console, stop its resident, replace
the app and reopen it. The station retains its saved configuration. Ask the
connected AI to apply the bundled default configuration using this request:

> Read `/Applications/CulsmaOS.app/Contents/Resources/hamilton/defaults/deck.json`.
> For my Hamilton local simulation station, create and validate a configuration
> draft with these contents. Read the current configuration fingerprint, apply
> the draft through `apply_configuration`, and wait for an applied receipt and
> a ready station. Keep my experiment files and history. Restart the station
> and verify that the applied configuration fingerprint is restored.

This applies the configuration through the OS so its active saved snapshot is
updated. The app also includes the unchanged PM180 example at
`Contents/Resources/hamilton/pm180.culs` and a small configuration check at
`Contents/Resources/hamilton/configuration-check.culs`. Copy either file into
`~/Culsma Hamilton/projects/` to open it from Files. PM180 has passed all 45 steps
in the Hamilton local model. Physical transfer accuracy requires device testing.

## Try multichannel pipetting

After selecting Hamilton and applying the bundled defaults to an existing station,
open **Files → Multichannel → columns.culs**. The example fills eight wells with
different volumes, mixes each well five times, then pools 10 µL from each well.
The expected result is 560 µL in stock, 10–80 µL in the eight sample wells, and
80 µL in the pool. The original CULS identities are preserved in the loading map;
logical well names need not equal the physical positions chosen for execution.

The local configuration declares channels 1–8 for the model. This does not
change or certify a physical workstation. The app includes Culsma 1.0.12rc1.

## Connect an external AI

Open the App first. For a stdio MCP client, use this command with no arguments:

```text
/Applications/CulsmaOS.app/Contents/MacOS/culsma-mcp
```

For Codex, add this entry to the user MCP configuration, or use the equivalent
MCP settings screen:

```toml
[mcp_servers.culsma_os]
command = "/Applications/CulsmaOS.app/Contents/MacOS/culsma-mcp"
```

For JSON-based clients, the App writes a configuration snippet to
`~/Library/Application Support/culsmaOS/desktop/mcp-config.json` on launch.
If you install elsewhere, use that generated command rather than the example path.
Restart or reconnect the AI client's MCP session after adding the server.
No token needs to be copied. The bridge and UI share the same station, files,
configuration database and request receipts. Physical loading confirmation is
reserved for a person; AI cannot assert that it inspected a real deck.

Try asking the AI to list experiment files, inspect `Transfer/transfer.culs`,
show the workstation, or read the current configuration. Changes to station setup
require the current revision/fingerprint and an explicit apply operation.

Codex configuration follows the [official MCP documentation](https://learn.chatgpt.com/docs/extend/mcp).
The App does not change your AI client's configuration automatically.

## Select a workstation with AI

The installed product provides `station_selection_status` and
`select_station_for_next_start`. Read the current selection, then pass its
`selected_profile` as `expected_selected_profile` with an installed `profile_id`.
The choice is saved for the next App start. It does not stop the current
resident, change its driver, or alter station files and run history.

When the reply requests a restart, quit and reopen CulsmaOS and reconnect the
MCP server. Use `station_status` to verify the actual running driver. The
`connected_profile` field identifies this MCP connection; it is not a hardware
observation. Selection also works while the App is closed.

## Troubleshooting and removal

Startup logs: `~/Library/Application Support/culsmaOS/desktop/launcher.log` and
`resident.log`. The following commands use the bundled runtime:

```sh
"/Applications/CulsmaOS.app/Contents/MacOS/culsma-status"
"/Applications/CulsmaOS.app/Contents/MacOS/culsma-stop"
```

Close the UI and stop the resident before replacing or removing the App.
Removing the App preserves experiments and run records. This app does not
install a system service, alter system Python, or install instrument software.

Dependency versions and license locations are recorded in
`CulsmaOS.app/Contents/Resources/Product.json`. Python license texts,
wheel license files and Flutter's license registry are included in the bundle.
