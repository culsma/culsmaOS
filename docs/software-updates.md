# Python component updates

The 0.2.4rc8 candidate changes the native review screen. Plan a full desktop
upgrade on both platforms. Record the selected generation and running packages
before upgrading. A previous selection can still override the bundled wheels
after an upgrade. Check the effective versions and the new resident after restart.
Preserve station data separately before testing rollback.

The update channel was introduced in Windows `internal-0.2.4rc4-windows2` and
Mac `internal-0.2.4rc5`. It requires a
product build containing `updates_bootstrap.py`.
Previously installed Apps need one normal installer upgrade to acquire this loader.
Thereafter Hamilton/Opentrons driver wheels, Culsma and OS Python code can be updated
without rebuilding or replacing the native application. Native Flutter binaries,
the Python runtime and new external runtime dependencies still use the full product
installer. No automatic update polling or in-flight code reload is performed.

## Release and application

1. Build the owning repository's release wheels. Bundle only trusted release artifacts:
   `python tools/build_component_update.py --wheel DRIVER.whl --output NEW_DIRECTORY`.
   Add another `--wheel` for coordinated OS/core/driver changes. The first material-type
   mapping update requires both OS and Hamilton driver changes.
2. Upload the bundle (`update.json` and its wheel files) to the station workspace using
   the existing file-transfer interface. Hashes detect corruption; a hash is not a
   publisher signature and does not establish a package's provenance.
3. Read MCP `software_update_status`. Pass its selected `generation` (or null for the
   bundled installation) as `expected_generation` to `stage_software_update` together
   with the workspace-relative `manifest_path`.
4. Call `select_software_update` with the returned generation and the same expected
   generation. Staging and selecting do not execute device commands or reload code.
5. Finish existing work, stop the resident, quit and restart the App and reconnect MCP.
   Check `running_generation`, `running_packages` and the station's new resident.
   `running_scope=calling_process` describes the MCP/CLI process, not proof that a
   previously running resident was restarted. Do not start a second resident to force
   activation while an old run still owns the station.
6. To revert, call `rollback_software_update` with the currently selected generation,
   then restart. This selects the previous component set; it does not revert protocols,
   station JSON, run history or database schemas. Code updates that change persistent
   schemas must supply a compatible migration/recovery plan separately.

The same use case is available through
`culsma-os software-update {status,stage,select,rollback} --root DIRECTORY`.
Staging takes `--manifest`; selection takes `--generation`; both changes and rollback
accept `--expected-generation`. The CLI is an engineering alternative; MCP is the
normal automation entrance.

Packages live in the App's persistent `software-updates/packages/<sha256>/site` folder.
A generation manifest selects a complete set of component overrides. Files are verified
against the wheel RECORD and an inventory before first import. Namespace ownership,
Python/version requirements and reverse requirements on changed components are checked.
The bundled installation and station files are not overwritten. Concurrent updates
use a process lock plus an expected-generation check. Driver discovery uses normal
Python entry points from the selected package paths.
On Windows, storage and import paths use extended-path syntax so deeply nested
wheel resources remain readable after moving into the final SHA256 directory.
This does not require changing the workstation's system-wide long-path setting.

Checks: `tests/modules/software_updates`, `tests/acceptance/test_mac_product.py`,
`tests/acceptance/test_windows_product.py`. Fresh-process activation and rollback are
integration tests; receipt/validation decisions have direct tests.
