# Independent water verification

Run each source separately: offline compilation, remote VENUS simulation, then an
operator-prepared physical water run. A simulation receipt is not a measurement
of delivered liquid or physical clearance. Do not resume a blood protocol.

| Source | Required behavior | Physical observation |
| --- | --- | --- |
| `01-tip-switch.culs` | 5, 150, 5 µL; configured 50, 300, 50 µL tips | Correct racks, pickup/ejection and delivered water |
| `02-small-transfer.culs` | One 5 µL transfer with the configured 50 µL tip | Actual starting fill, detected level, selected height, delivered volume |
| `02b-small-transfer-known-fill.culs` | Fill a tube with 200 µL, then transfer 5 µL using a 50 µL tip | Separate diagnostic for a program-created fill; does not validate unknown-fill live detection |
| `03-mix-five.culs` | Fill 205 µL, then exactly five 150 µL self-transfers | Tip motion, bubbles/residue, before/after independent volume or mass measurement |

The source `load` quantities declare protocol demand, not measured physical fill
levels. Record actual loading separately. Bind logical containers through the
normal workstation/loading plan. Do not hardcode a rack position in the sources.

Current mixing is a baseline of individual aspirate/dispense actions. Passing its
checks does **not** establish continuous in-well native mixing. The requested
continuous variant must separately demonstrate exactly five full 150 µL cycles,
no extra main aspiration, no intermediate well exit and normal final clearance.
Native mix settings and explicit step end-height control are distinct mechanisms;
do not lower global travel height to implement this.

Each run must retain source hash, configuration fingerprint, loaded component
versions, selected tip model/position, generated parameters, native receipts and
trace. Adaptive selection already logs the detected surface, estimated source
volume, mode and height. These estimates do not replace independent measurements.

Acceptance code: `tests/integration/test_pipetting_verification_sources.py`.
