# Hamilton multichannel execution

`columns.culs` uses ordinary CULS statements: eight different fill volumes,
five rounds of same-well mixing, then eight sources pooled into one destination.
The expected final volumes are 560 µL in stock, 10–80 µL in the eight sample
wells, and 80 µL in the pool. Mixing preserves the material quantities.

Use the normal OS loading/confirmation workflow. Select a Hamilton workstation
with compatible labware and explicitly declared installed/available channels.
No native HSL debug entry point is involved. No physical station is configured
or started by this example.

For full-method grouping, use the driver's `execution_strategy: "batch"`.
The OS preserves dependencies; the driver checks source and target phases
separately. A narrow common source is aspirated sequentially, whereas a
compatible reservoir can use multiple access positions. Pooling can aspirate
in parallel and dispense sequentially. In one batch method, each mixing lane
keeps its own tip across the five rounds. Separate stepwise methods finish
their tip lifecycles independently.

The local integration test is
`tests/modules/device_manager/instruments/pipetting/test_hamilton_channel_batches.py`.
Its fixtures cover stepwise and batch execution, retained magnetic separation,
pooling and looped mixing. Physical accuracy and mechanical commissioning
remain separate from model acceptance.
