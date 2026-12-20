"""Exercise OS receipt persistence with the software-only test port."""

from contextlib import contextmanager

import pytest

from culsma_os.bootstrap import OSApplicationFactory
from culsma_os.developer_tools.adapters.external_fixture import ExternalFixtureSimulator
from culsma_os.program_manager.models import HostBuildContext
from tests.support.common import FakeSessionFactory, ProgramFixture


@contextmanager
def open_simulation(root, devices):
    context = HostBuildContext(
        root / "os.sqlite3", "fake", None, root / "artifacts", station_root=root / "station"
    )
    app = OSApplicationFactory({"fake": devices}).build(context, external_simulation=True)
    try:
        app.client.start()
        yield app.client
    finally:
        app.close()


def test_label_receipt_survives_restart_without_duplicate_dispatch(tmp_path):
    devices = FakeSessionFactory()
    with open_simulation(tmp_path, devices) as client:
        source_id = client.submit_run(ProgramFixture.request())
        source = client.run_until_settled(source_id)
        assert source.status == "completed"
        assert len(devices.ports[-1].executions) == 2
        material = client.result(source_id).user_result["os"]["registered_material"]
        containers = material["state"]["containers"]
        [(ref, metadata)] = [
            (key, row["metadata"]) for key, row in containers.items()
            if row["metadata"]["allocation_name"] == "source"
        ]
        allocation = metadata["allocation_step_id"]
        handoff = client.external_simulation
        request = handoff.begin(
            source_id, ProgramFixture.request(), "label-check", (ref,), {allocation: ref}, ("label",)
        )
        key = request["handoff_id"]
        assert handoff.get(key)["status"] == "awaiting_external_result"
        with pytest.raises(ValueError, match="EXTERNAL_RECEIPT_REQUIRED"):
            handoff.start_continuation(key)

    with open_simulation(tmp_path, devices) as client:
        handoff = client.external_simulation
        assert handoff.get(key)["request"] == request
        scanner = ExternalFixtureSimulator({
            "label-check": {
                "outcome": "completed",
                "sample_ids": [ref],
                "observations": {"label": "test-label"},
                "returned_samples": {
                    allocation: {**request["expected_returns"][allocation], "returned_sample_id": "test-label"}
                },
            }
        })
        receipt = scanner.execute(request)
        for invalid, error in (
            ({"mode": "physical"}, "EXTERNAL_RECEIPT_MISMATCH"),
            ({"handoff_id": "unrelated"}, "EXTERNAL_RECEIPT_MISMATCH"),
            ({"request_fingerprint": "stale"}, "EXTERNAL_RECEIPT_MISMATCH"),
            ({"outcome": "unknown"}, "EXTERNAL_RECEIPT_MISMATCH"),
            ({"observations": {}}, "EXTERNAL_OBSERVATION_FIELDS_MISMATCH"),
            ({"returned_samples": {}}, "EXTERNAL_RETURN_SAMPLES_MISMATCH"),
        ):
            with pytest.raises(ValueError, match=error):
                handoff.accept(key, {**receipt, **invalid})
            assert handoff.get(key)["receipt"] is None
        accepted = handoff.accept(key, receipt)
        assert accepted["status"] == "receipt_accepted"
        assert accepted["continuation_run_id"] is None
        assert not devices.ports[-1].executions

    with open_simulation(tmp_path, devices) as client:
        handoff = client.external_simulation
        assert handoff.get(key) == accepted
        assert handoff.accept(key, receipt) == accepted
        with pytest.raises(ValueError, match="EXTERNAL_RECEIPT_CONFLICT"):
            handoff.accept(key, {**receipt, "observations": {"label": "different"}})
        assert handoff.get(key) == accepted
        next_id = handoff.start_continuation(key)
        assert next_id != source_id
        assert client.get_run(next_id).simulation_only
        assert not devices.ports[-1].executions

    with open_simulation(tmp_path, devices) as client:
        handoff = client.external_simulation
        assert handoff.start_continuation(key) == next_id
        assert client.run_until_settled(next_id).status == "completed"
        assert handoff.get(key)["status"] == "completed"
        assert not client.lifecycle.operations.resource.occupied()

    with open_simulation(tmp_path, devices) as client:
        handoff = client.external_simulation
        assert handoff.accept(key, receipt)["status"] == "completed"
        assert handoff.start_continuation(key) == next_id
        assert client.run_until_settled(next_id).status == "completed"
        assert client.get_run(source_id) == source
        assert [len(port.executions) for port in devices.ports] == [2, 0, 0, 2, 0]
