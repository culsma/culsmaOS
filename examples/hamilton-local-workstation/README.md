# Hamilton local workstation configuration

This configuration supports two 2.2 mL deep-well plates (E2/E4), HHS thermal
holding and passive magnetic separation in the Mac local model. It uses the
ordinary OS CULS run/setup/resume flow. No remote agent or physical instrument is
used. HHS loading is a declared local fixture and magnetic placement is modelled;
this acceptance does not validate robot trajectories or physical collisions.

## Files and packaging

- `defaults/deck.json`: layout, usable capacities, well maps and processing modules.
- `defaults/loadout.json`: initial local simulation template.
- `profiles/magnetic/loadout.json`: magnetic local simulation template.
- `defaults/transfer.culs`: initial simple transfer example.
- `configuration-check.culs`: separate two-plate thermal/magnetic acceptance case.
- `pm180.culs`: original PM180 experiment, with volumes and timing unchanged.

The three configuration files are JSON and can be loaded externally. They are
not a sufficient repair for the published driver: its aspiration resolver read
legacy magnetic `labware` names after configuration saving had converted those
to `labware_models`. The driver fix resolves compatible inventory in both forms.
Ship this fix together with the configuration, rather than asking users to copy
JSON into the older application and claiming the problem is solved.

`tools/build_mac_product.py` includes defaults and profiles beside the Hamilton
wheel. The launcher prefers these bundled templates; older addon-only installs
retain their fallback. Existing user station configuration is preserved on
upgrade. For an existing station, apply the new deck through the OS configuration
save/validate/apply workflow, retaining the current revision and fingerprint.
The resident can restore an active configuration snapshot from its database.
Replacing the startup deck alone does not replace that snapshot and can trigger
HOST_CONFIGURATION_MISMATCH. Delivery acceptance must apply the new configuration
through the OS, check the active fingerprint, restart, and verify that the same
configuration is restored. This sequence has passed isolated local acceptance. The recipient station
requires the same application step during delivery. Preserve the existing configuration and experiment history.

## Verification

With the OS and repaired Hamilton driver installed in the selected Python
environment:

```sh
python tools/check_hamilton_local_configuration.py \
  --bundle examples/hamilton-local-workstation \
  --output run-artifacts/hamilton-configuration-check
```

The output must be a new directory. The check uses isolated station state and
verifies all 13 effects, final liquid volumes, 305 seconds of virtual processing,
returned plates and no attached tip. It never uses the operator's active station.
The acceptance test is `tests/acceptance/test_hamilton_local_configuration.py`.

Local verification on 2026-12-02 passed. The original PM180 experiment now
completes all 45 steps with its original volumes and timing, using the extracted
repaired wheel. The 180 -> 160 uL deep-well transfer selects fixed height 0.6 mm,
with capacitive detection and liquid following disabled. The channel's revision 2
fixed-height policy requires the inlet below the terminal surface including
positioning uncertainty, without an extra immersion allowance. Automatic selection
retains its following-depth policy. This is local model acceptance; physical
volume accuracy still requires measurement.

`tests/acceptance/test_hamilton_configuration_upgrade.py` verifies applying the
new configuration to a resident with a saved old configuration and restoring it
after restart, while preserving the original startup deck and activation history.
The application step belongs in the upgrade instructions and must use the active
resident configuration API. A new complete app has not yet been published.

The Mac builder now runs both the 13-step configuration case and the original
45-step PM180 case against the extracted driver wheel,
bundled dependencies and bundled JSON before signing. It also reads and verifies
every indexed hardware profile revision and generates every owned labware model.
`tools/test_mac_station_selection.py` now tests a fresh user home without an
external Hamilton addon. A completed DMG and recipient upgrade still require
installed-app acceptance, including the saved active configuration described above.
