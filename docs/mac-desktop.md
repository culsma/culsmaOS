# CulsmaOS for Apple Silicon Mac

Requires macOS 15 or later. The app includes Python, an MCP bridge and the official Opentrons simulator. The Hamilton edition also includes the Hamilton local simulator.

## Install and try the Hamilton pre-release

1. Quit the old console. For upgrades, stop its resident using the installed app’s `Contents/MacOS/culsma-stop` command.
2. Open the DMG, drag **CulsmaOS.app** to **Applications**, eject the image and open the installed app. This pre-release has an ad-hoc signature. If Gatekeeper blocks launch, use **System Settings → Privacy & Security → Open Anyway** after verifying the download.
3. A fresh Hamilton edition opens the Hamilton local simulator. An upgrade keeps the previous station. To select Hamilton on an upgrade, quit and stop the old resident, run `/Applications/CulsmaOS.app/Contents/MacOS/culsma-select-hamilton`, then reopen.
4. Open **Files → Experiments → Transfer → transfer.culs**, double-click the file, select **Run simulation** and confirm the loading plan when prompted.
5. The Hamilton example completes 13 steps and leaves 100 µL in each of A1, A2 and A3. The app saves the Hamilton workspace in `~/Culsma Hamilton`.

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
