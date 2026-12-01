# Hamilton execution acceptance

Updated 2026-12-01. The OS supports explicit simulation and physical execution
selection; the Hamilton VENUS driver provides the corresponding implementations.
A selected mode must have an implementation and a valid station configuration.
The OS does not impose a universal simulation-only device-registration rule.

Design and ownership: [OS/driver behavior](../../../culsma-design/architecture/automation/behavior-contract.md)
and [execution selection](../../../culsma-design/architecture/execution-mode-selection.md).

Use local tests for planning, configuration and modeled outcomes; use VENUS
simulation to verify generated methods against the installed vendor environment;
record authorized physical runs and independently measured outcomes separately.
A successful simulator receipt is not evidence that a physical transfer occurred.
Actual execution still uses the user's authorization, loading state and device readiness.

The bundled Transfer regression is checked by
[check_local_transfer.py](../../tools/check_local_transfer.py) through normal CLI
run/setup/resume, including completed steps and final liquid volumes. Windows
[product smoke](../../tools/windows/smoke_product.py) includes that check.
These checks do not claim new physical commissioning.

The superseded 2026-11-06 milestone document has been removed. Its then-missing
physical execution path is not a current product restriction.
