"""One run entry and one recovery boundary, independent of vendors."""
import ast

from tests.support.architecture.architecture import SRC


class TestRunExecutionArchitecture:
    def test_scheduler_does_not_import_lifecycle_policy(self):
        for path in (SRC / "scheduler").rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text())):
                if not isinstance(node, (ast.Import, ast.ImportFrom)):
                    continue
                names = [alias.name for alias in node.names]
                if isinstance(node, ast.ImportFrom) and node.module:
                    names.append(node.module)
                for name in names:
                    assert "lifecycle_manager" not in name.split("."), (path, node.lineno)

    def test_no_scheduler_mode_or_restart_forwarders(self):
        for path in SRC.rglob("*.py"):
            tree = ast.parse(path.read_text())
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "ExecutionMode":
                    assert path == SRC / "driver_framework/execution_mode.py"
                    assert node.attr in {"PHYSICAL", "SIMULATION"}
                if isinstance(node, ast.FunctionDef):
                    assert node.name not in {"prepare_restart", "execute_stepwise", "preferred_execution_mode"}
                if isinstance(node, ast.ClassDef):
                    assert node.name != "ExecutionStrategyInteractor"

    def test_lifecycle_delegates_advancement_without_selecting_a_mode(self):
        tree = ast.parse((SRC / "lifecycle_manager/run/lifecycle.py").read_text())
        lifecycle = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "RunLifecycle")
        advance = next(node for node in lifecycle.body if isinstance(node, ast.FunctionDef) and node.name == "schedule_once")
        calls = [node.func for node in ast.walk(advance) if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)]
        assert not any(call.attr in {"dispatch_ready", "prepare_ready_run", "prepare_batch"} for call in calls)
        assert sum(call.attr == "execute" and isinstance(call.value, ast.Attribute)
                   and call.value.attr == "run_execution" for call in calls) == 1

    def test_execution_uses_only_driver_gateway_and_public_recovery_contract(self):
        tree = ast.parse((SRC / "scheduler/interactors.py").read_text())
        execution = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "RunExecution")
        text = ast.unparse(execution)
        assert not any(value in text for value in ["culsma_driver_hamilton", "culsma_opentrons", ".repository", ".gateway.port"])
        ports = ast.parse((SRC / "scheduler/models.py").read_text())
        port = next(node for node in ports.body if isinstance(node, ast.ClassDef) and node.name == "RunExecutionPort")
        assert [node.name for node in port.body if isinstance(node, ast.FunctionDef)] == ["execute"]
