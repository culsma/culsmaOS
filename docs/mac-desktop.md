# CulsmaOS 0.2.4rc1 for Mac

Apple Silicon Mac, macOS 15 or later. This application runs the official
Opentrons simulator locally. It does not connect to physical instruments.
Python, the simulator and an isolated MCP bridge are included; no developer tools
or separate Python installation are needed.

## Install and try

1. Download the `.dmg` from the [Mac pre-release](https://github.com/culsma/culsmaOS/releases/tag/0.2.4rc1).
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

## Existing Hamilton workstations

This build includes the corrected Hamilton driver. Quit the old console, stop its resident and replace the app. Reopen it with your existing Hamilton local workstation selected. Station files and user programs stay in their existing locations.

When moving a Hamilton local station to another Mac, copy its `deck.json`, `loadout.json` and `transfer.culs` to `~/Library/Application Support/culsmaOS/addons/hamilton/defaults/` before selecting `hamilton-local`. Use the workstation selection procedure below and restart the app. Your existing Transfer program can then be opened from Files.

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
