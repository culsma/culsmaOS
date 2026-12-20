"""Read detailed reports without changing the saved run or its execution state."""
from ..models import HostContractError
from culsma_os.run_progress.source import RunProgressSource


class RunInspector:
    def __init__(self, tasks, report, connections, language, evidence=None):
        self.tasks, self.report, self.connections = tasks, report, connections
        self.language, self.evidence = language, evidence

    def execute(self, request):
        if request.action not in {"status", "evidence"}:
            raise ValueError("RUN_INSPECTION_ACTION_INVALID")
        record = self.tasks.get(request.run_id)
        if request.action == "evidence":
            return self.get_evidence(record)
        response = record.build_summary()
        try:
            response["result"] = self.report.build(record).user_result
        except HostContractError as error:
            response.update(result={}, report_error=str(error))
        return response

    def get_evidence(self, record):
        if self.evidence is None:
            raise ValueError("RUN_EVIDENCE_UNAVAILABLE")
        result = self.evidence.execute(record.run_id)
        if result.get("progress") is not None:
            try:
                plan, statements = self.language.get_progress_source(record.checkpoint)
            except HostContractError as error:
                result["progress_source_error"] = str(error)
            else:
                result["progress"] = RunProgressSource.resolve_active_statements(
                    result["progress"], plan, statements)
        return result

    def close(self):
        for connection in self.connections:
            connection.close()
