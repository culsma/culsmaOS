"""Language-to-OS centrifuge mapping, independent of any instrument or SDK."""
from culsma.domains.agitation import AgitationMode
from culsma.pipeline.external_boundary import DEFAULT_EXTERNAL_PARAMETER_NORMALIZER
from culsma_os.device_manager.instruments.execution_models import CentrifugeIntent, CentrifugeSeparationIntent, ProcessingMethodProfile
from .processing_arguments import ProcessingArgumentsInteractor
from .processing_intents import OrbitalShakePreparationInteractor, VortexPreparationInteractor
from .magnetic_intents import MagneticPreparationInteractor


class CentrifugePreparationInteractor:
    def __init__(self, arguments=None):
        self.arguments = arguments or ProcessingArgumentsInteractor()

    def resolve_intent(self, pending):
        step = pending.prepared.runtime_step
        if (step.op != "agit"
                or set(step.gate or {}) - {"entry", "entry_kind", "entry_name",
                                          "separation_scopes", "separation_entry", "separation_scope_ends"}
                or set(step.args) != {"sample", "mode", "drive", "duration"}):
            raise ValueError("PROCESSING_CENTRIFUGE_SCOPE_UNSUPPORTED")
        args = DEFAULT_EXTERNAL_PARAMETER_NORMALIZER.normalize_runtime_arguments("agit", step.args)
        if args["mode"] is not AgitationMode.CENTRIFUGE:
            raise ValueError("PROCESSING_CENTRIFUGE_MODE_UNSUPPORTED")
        drive = self.arguments.quantity(args["drive"], {"g": 1, "rpm": 1})
        duration = self.arguments.quantity(args["duration"], {"s": 1, "min": 60, "h": 3600})
        if drive <= 0 or duration <= 0:
            raise ValueError("PROCESSING_CENTRIFUGE_QUANTITY_INVALID")
        proposal = pending.prepared.material_result
        if proposal is None or not proposal.ok or proposal.delta.get("op") != "agit":
            raise ValueError("PROCESSING_MATERIAL_PROPOSAL_INVALID")
        targets = self.arguments.targets(pending.before_material_state, [args["sample"]])
        return CentrifugeIntent(step.step_id, self.arguments.physical_targets(pending, targets),
                                drive, args["drive"]["unit"], duration)


class AgitationPreparationInteractor:
    """Dispatch language agitation modes to injected capability planners."""
    def __init__(self, mode_planners=None):
        self.mode_planners = ({AgitationMode.SHAKE: OrbitalShakePreparationInteractor(),
                               AgitationMode.VORTEX: VortexPreparationInteractor(),
                               AgitationMode.CENTRIFUGE: CentrifugePreparationInteractor()}
                              if mode_planners is None else dict(mode_planners))

    def resolve_intent(self, pending):
        step = pending.prepared.runtime_step
        if step.op != "agit":
            raise ValueError("PROCESSING_AGITATION_SCOPE_UNSUPPORTED")
        args = DEFAULT_EXTERNAL_PARAMETER_NORMALIZER.normalize_runtime_arguments("agit", step.args)
        planner = self.mode_planners.get(args.get("mode"))
        if planner is None:
            raise ValueError("PROCESSING_AGITATION_MOTION_UNSUPPORTED")
        return planner.resolve_intent(pending)


class CentrifugeSeparationPreparationInteractor:
    program_name = "centrifuge_program"
    operation = "sep"
    fields = {"drive", "keep_source"}

    def requires_coast(self, gate):
        """Bind layer preservation to a coast stop only on density-gradient runs."""
        constraint = gate.get("constraint")
        if constraint is None:
            return False
        from culsma.domains.constraints import ConstraintRequirement
        if (self.operation == "frac" and isinstance(constraint, dict)
                and not (constraint.keys() - {"requirements", "options", "requirement_types"})
                and not constraint.get("options") and not constraint.get("requirement_types")
                and constraint.get("requirements") == [ConstraintRequirement.PRESERVE_LAYERING]):
            return True
        raise ValueError("PROCESSING_CENTRIFUGE_REQUIREMENT_UNSUPPORTED")

    def __init__(self, arguments=None):
        self.arguments = arguments or ProcessingArgumentsInteractor()

    def resolve_intent(self, pending):
        from culsma.runtime.material.args import arg_call, call_arg_value
        step = pending.prepared.runtime_step
        if (step.op != self.operation or not {"sample", "program"} <= set(step.args)
                or set(step.args) - {"sample", "program", "component_fates"}
                or set(step.gate or {}) - {"entry", "entry_kind", "entry_name", "protocol_name", "constraint", "separation_scopes", "separation_entry", "separation_scope_ends", "env", "env_layers", "env_targets"}):
            raise ValueError("PROCESSING_CENTRIFUGE_SEPARATION_SCOPE_UNSUPPORTED")
        program = arg_call(step.args["program"])
        if program is None or program.get("name") != self.program_name:
            raise ValueError("PROCESSING_CENTRIFUGE_PROGRAM_UNSUPPORTED")
        entries = program.get("args", [])
        names = [a.get("name") for a in entries]
        if (set(names) - self.fields or "drive" not in names
                or len(names) != len(set(names))):
            raise ValueError("PROCESSING_CENTRIFUGE_PROGRAM_UNSUPPORTED")
        quantity = call_arg_value(program, "drive")
        drive = self.arguments.quantity(quantity, {"g": 1, "rpm": 1})
        if drive <= 0:
            raise ValueError("PROCESSING_CENTRIFUGE_QUANTITY_INVALID")
        targets = self.arguments.targets(pending.before_material_state, [step.args["sample"]])
        proposal = pending.prepared.material_result
        if (len(targets) != 1 or proposal is None or not proposal.ok
                or proposal.delta.get("op") != self.operation or proposal.delta.get("mode") != "contents_state"
                or proposal.delta.get("contents_state", {}).get("program_kind", proposal.delta.get("program_kind")) != self.program_name
                or proposal.delta.get("source") != targets[0].container_id):
            raise ValueError("PROCESSING_CENTRIFUGE_PROPOSAL_UNSUPPORTED")
        gate = step.gate or {}
        duration = None
        conditions = ()
        if any(key in gate for key in ("env", "env_layers", "env_targets")):
            from .processing_intents import ShakingPreparationInteractor
            env = gate.get("env", {})
            if "duration" not in env:
                raise ValueError("PROCESSING_CENTRIFUGE_ENVIRONMENT_DURATION_REQUIRED")
            duration = self.arguments.quantity(env["duration"], {"s": 1, "min": 60, "h": 3600})
            if duration <= 0:
                raise ValueError("PROCESSING_DURATION_INVALID")
            conditions = ShakingPreparationInteractor(self.arguments).environment_conditions(pending, targets, duration)
        return CentrifugeSeparationIntent(step.step_id, self.arguments.physical_targets(pending, targets),
                                          drive, quantity["unit"], duration, conditions, self.program_name, self.requires_coast(gate))


class DensityGradientPreparationInteractor(CentrifugeSeparationPreparationInteractor):
    program_name = "density_gradient_program"
    operation = "frac"
    fields = {"axis", "order", "bins", "drive"}


class SeparationPreparationInteractor:
    def __init__(self, program_planners=None):
        self.program_planners = ({"magnetic_program": MagneticPreparationInteractor(),
            "centrifuge_program": CentrifugeSeparationPreparationInteractor()}
            if program_planners is None else dict(program_planners))

    def resolve_intent(self, pending):
        from culsma.runtime.material.args import arg_call
        step = pending.prepared.runtime_step
        program = arg_call(step.args.get("program"))
        planner = self.program_planners.get(program.get("name")) if program is not None else None
        if step.op != "sep" or planner is None:
            raise ValueError("PROCESSING_SEPARATION_PROGRAM_UNSUPPORTED")
        return planner.resolve_intent(pending)
