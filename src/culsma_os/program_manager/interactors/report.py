"""Combine one saved run with language results and OS evidence."""
from dataclasses import replace

from culsma.common.diagnostics import Diagnostic
from culsma.pipeline.plan_nodes import PlanStepTree
from culsma_os.lifecycle_manager.run.context import RunRecord
from ..models import HostedRunResult


class RunReportBuilder:
    def __init__(self, language, material, setup=None, evidence=None, fault_reader=None):
        self.language, self.material = language, material
        self.setup = setup
        self.evidence = evidence
        self.fault_reader = fault_reader

    @staticmethod
    def get_mode(mode):
        """Only a persisted run mode identifies simulation versus hardware."""
        return mode if mode in ('simulation', 'physical') else 'unknown'

    def get_receipt_faults(self, run_id):
        if self.fault_reader is not None:
            return self.fault_reader(run_id)
        if self.evidence is None:
            return []
        faults = []
        for attempt in self.evidence.attempts_for_run(run_id):
            receipt = self.evidence.find_evidence(attempt.effect_id)
            if receipt is None or receipt.outcome == "completed":
                continue
            if (receipt.run_id, receipt.attempt_id, receipt.effect_id, receipt.mode) != (
                    run_id, attempt.attempt_id, attempt.effect_id, attempt.mode):
                continue
            faults.extend((attempt, fault) for fault in receipt.payload.get("faults", ()))
        return faults

    def build_diagnostics(self, plan, receipt_faults):
        steps = {step.step_id: step for protocol in plan.plans for step in PlanStepTree.walk(protocol.steps)}
        diagnostics = []
        for attempt, fault in receipt_faults:
            if not isinstance(fault, dict) or fault.get("reason") != "culsma.operation.completion_unconfirmed":
                continue
            operation_id = attempt.context.get("step_id")
            step = steps.get(operation_id)
            if step is None and isinstance(operation_id, str):
                parent_id, marker, ordinal = operation_id.rpartition("/motion/")
                if marker and ordinal.isdecimal():
                    step = steps.get(parent_id)
            details = fault.get("native_details")
            details = details if isinstance(details, dict) else {}
            kind = details.get("operation_kind")
            operation = kind.replace("_", " ") if isinstance(kind, str) and kind else "device operation"
            context = fault.get("context")
            context = context if isinstance(context, dict) else {}
            device = " / ".join(value for value in (context.get("device"), context.get("module")) if isinstance(value, str) and value)
            location = f" on {device}" if device else ""
            message = f"Completion is not confirmed for {operation}{location}."
            original = details.get("message")
            if isinstance(original, str) and original:
                exception_type = details.get("exception_type")
                prefix = f"{exception_type}: " if isinstance(exception_type, str) and exception_type else ""
                message += f" {prefix}{original}"
            diagnostic = Diagnostic(
                "OS_DEVICE_OPERATION_UNCONFIRMED", message, step.span if step else None,
                node_id=step.step_id if step else operation_id,
            )
            if diagnostic not in diagnostics:
                diagnostics.append(diagnostic)
        return diagnostics

    def build(self, record: RunRecord) -> HostedRunResult:
        run_id = record.run_id
        result, plan, preflight, workflow = self.language.get_report_inputs(record.checkpoint)
        receipt_faults = self.get_receipt_faults(run_id) if record.status != "completed" else []
        faults = list(record.faults)
        for _, fault in receipt_faults:
            if fault not in faults:
                faults.append(fault)
        report = dict(result.user_result or {})
        if record.status != "completed":
            diagnostics = self.build_diagnostics(plan, receipt_faults)
            if diagnostics:
                report["diagnostics"] = [d.to_dict() for d in diagnostics]
                alerts = [f"{d.code}: {d.message}" for d in diagnostics]
            elif record.status == "failed" and result.settled and not result.ok and result.diagnostics:
                # The language report already describes this terminal failure.
                alerts = []
            else:
                diagnostics = [Diagnostic("OS_RUN_UNSETTLED", record.error or record.status, plan.span)]
                alerts = [record.error or record.status]
            report["ok"] = False
            report["alerts"] = [*report.get("alerts", ()), *alerts]
            result = replace(
                result,
                diagnostics=[*result.diagnostics, *diagnostics],
            )
        report["os"] = {
            "run_id": run_id,
            "status": record.status,
            "body_outcome": record.body_outcome,
            "body_error": record.body_error,
            "faults": faults,
            "mode": "unknown",
            "unresolved_material_effects": self.material.uncertainties(run_id),
        }
        report["os"]["preflight"] = preflight
        if workflow is not None:
            report["os"]["workflow_simulation"] = workflow
            report["os"]["mode"] = "simulation"
        if self.setup is not None:
            try:
                report['os']['setup'] = self.setup.get(run_id)
            except KeyError:
                if getattr(self.setup, 'enabled', None) and self.setup.enabled():
                    report['os']['setup'] = {'phase': 'planning_failed', 'error': record.error}
        try:
            material = self.material.get_registered_material(run_id)
            report["os"]["mode"] = self.get_mode(material["mode"])
            report["os"]["registered_material"] = material
        except KeyError:
            pass
        return replace(result, user_result=report)
