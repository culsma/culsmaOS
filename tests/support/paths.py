from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

HAMILTON_TRANSFER = ROOT / "tests/fixtures/driver_framework/hamilton"


def station_layout_fixture():
    """Resolve the site layout supplied for native import acceptance."""
    import os
    fixture = os.environ.get("CULSMA_OS_TEST_HAMILTON_LAYOUT")
    if not fixture:
        import pytest
        pytest.skip("Native import acceptance requires CULSMA_OS_TEST_HAMILTON_LAYOUT")
    if not Path(fixture).is_file():
        raise FileNotFoundError(f"Configured station acceptance layout does not exist: {fixture}")
    return Path(fixture)


def opentrons_adapter_path():
    """Locate the plugin-owned adapter without assuming a sibling checkout."""
    from importlib.resources import files
    return files('culsma_opentrons').joinpath('integrations/culsma_os/adapters.py')
