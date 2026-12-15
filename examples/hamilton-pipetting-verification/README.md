# Independent Hamilton pipetting checks

Run each source separately. Check compilation and VENUS simulation before an
operator-prepared run with the specified materials. Water and bead checks have
different starting conditions. Simulation cannot measure delivery or clearance.

| Source | Required behavior | Physical observation |
| --- | --- | --- |
| `01-tip-switch.culs` | 5, 150, 5 µL; configured 50, 300, 50 µL tips | Correct racks, pickup/ejection and delivered water |
| `02-small-transfer.culs` | One 5 µL transfer with the configured 50 µL tip | Actual starting fill, detected level, selected height, delivered volume |
| `02-small-transfer-plate.culs` | Same unknown-fill 5 µL check, receiving into plate A5 | Original reagent-tube geometry; fresh receiving well |
| `02b-small-transfer-known-fill.culs` | Fill a tube with 200 µL, then transfer 5 µL using a 50 µL tip | Separate diagnostic for a program-created fill; does not validate unknown-fill live detection |
| `03-mix-five.culs` | Fill 205 µL, then exactly five 150 µL self-transfers | Tip motion, bubbles/residue, before/after independent volume or mass measurement |
| `04-bead-transfer-plate.culs` | Independent 5 µL reagent transfer into plate A6 after water verification | Homogeneous stock, actual fill, successful pickup and delivery; no blood protocol |
| `05-bead-pbs-mix.culs` | Buffer and bead mixing in A6 | Start with an empty well, independent of check 04 |
| `06-bead-pbs-mix-repeat.culs` | Independent repeat in A7 | Verify the new well and starting contents |
| `07-a7-mix-only.culs` | Mixing only, with pre-existing contents in A7 | Historical recovery case. Do not chain after a successful check 06 |
| `12-E4-G1-G3-pbs-beads-magnet-collect-20261215.culs` | Integrated buffer and bead check across G1–G3 | Start with empty wells and collection tube. Check actual recovery independently |

The source `load` quantities declare protocol demand, not measured physical fill
levels. Record actual loading separately. Bind logical containers through the
normal workstation/loading plan. Do not hardcode a rack position in the sources.

The current driver lowers compatible same-well steps to native continuous mixing.
The 2026-12-11 VENUS simulation passed with five 150 µL cycles and zero extra main
aspiration. Physical acceptance must still observe no intermediate well exit,
normal final clearance, and independently measure any liquid loss.
Native mix settings and explicit step end-height control are distinct mechanisms;
do not lower global travel height to implement this.

Each run must retain source hash, configuration fingerprint, loaded component
versions, selected tip model/position, generated parameters, native receipts and
trace. Adaptive selection already logs the detected surface, estimated source
volume, mode and height. These estimates do not replace independent measurements.

Acceptance code: `tests/integration/test_pipetting_verification_sources.py`.

For the commissioned Hamilton station, retain the operator-confirmed water trough
at site 4 and receiving plate at E4. The small-volume probe uses the original
reagent location (blue tube rack position 31); load water for the water test and
the reagent only for the separately identified bead test. These are configuration
bindings, not source-level hardware addresses. Existing contents are not assumed
to have been replaced. The loading panel must show the exact material for each
test. Use fresh receiving wells; do not declare a used well empty without the
operator's update. The successful 50/300/50 tip-switch water run need not be
repeated merely to consume another three tips.
