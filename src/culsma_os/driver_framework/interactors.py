from culsma_os.resource_manager.models import ConsumableContract
from culsma_os.diagnostics.models import OperationKind
from culsma_os.diagnostics.reporting import DiagnosticReporter
from .models import (
    DeviceExecutionPort,
    PreparedDevicePlan,
    DeviceReceiptMapper,
    ReceiptOutcome,
)
from culsma_os.device_manager.models import DeviceAccessPort
from contextlib import contextmanager
from importlib.metadata import entry_points
from typing import Iterator, cast
from culsma_os.system.layout.ports import MotionDevicePort
from culsma.driver.interface import Driver
from culsma.driver.stub import StubDriver
from .models import DriverBuildContext, DriverFactory, DriverLoadError


class DriverGatewayInteractor:

    def __init__(
        self,
        port: DeviceExecutionPort,
        device: DeviceAccessPort,
        receipt_mapper: DeviceReceiptMapper,
        reservations=None,
    ):
        self.port = port
        self.device = device
        self.receipt_mapper = receipt_mapper
        self.reservations = reservations
        self.feedback = FeedbackContractInteractor(device)
        self.legacy_method_selections = None
        self.progress = None

    def execute_observed(self, plan, attempt_id, operation):
        if self.progress is None:
            return operation()
        return self.progress.execute_with_progress(self.port, plan, attempt_id, operation)

    def prepare_vendor(self, operation, operation_id, *arguments):
        try:
            return operation(*arguments)
        except Exception as error:
            mapped = getattr(self.receipt_mapper, 'preparation', lambda error, identity: error)(error, operation_id)
            if mapped is error:
                raise
            raise mapped from error

    def prepare(self, effect_id, intent, context, bindings, completion_unit="operation"):
        self.device.validate_ready(context)
        if self.legacy_method_selections is not None:
            self.legacy_method_selections.require_unbound(context.run_id)
        self.feedback.require_unit(context, completion_unit)
        self.require_selection(intent, context)
        self.validate_material(context, bindings)
        with_material = getattr(self.port, "prepare_with_material", None)
        channel_transfer=getattr(self.port,'prepare_channel_transfer',None)
        channels=getattr(self.port,'describe_pipetting_channels',None)
        if callable(channel_transfer) and callable(channels) and len(intent.aliquots)>1:
            from culsma_os.device_manager.instruments.pipetting.batching.planning import PipettingBatchPlanning
            capability = channels()
            batches = PipettingBatchPlanning().plan_group((intent,), capability['available'],
                select_head=capability.get('head96', False))
            vendor_plan=self.prepare_vendor(channel_transfer,intent.step_id,intent,bindings,context.expected_material,batches.as_dict())
        elif callable(with_material):
            vendor_plan = self.prepare_vendor(with_material, intent.step_id, intent, bindings, context.expected_material)
        else:
            vendor_plan = self.prepare_vendor(self.port.prepare, intent.step_id, intent, bindings)
        return PreparedDevicePlan(
            effect_id, intent, context, vendor_plan,
            self.feedback.freeze(self.port.describe(vendor_plan), context, completion_unit, (intent.step_id,))
        )

    def prepare_processing(self, effect_id, intent, context, bindings):
        self.device.validate_ready(context)
        if self.legacy_method_selections is not None:
            self.legacy_method_selections.require_unbound(context.run_id)
        self.feedback.require_unit(context, "operation")
        vendor_plan = self.prepare_vendor(self.port.prepare_processing, intent.step_id, intent, bindings)
        return PreparedDevicePlan(effect_id, intent, context, vendor_plan,
            self.feedback.freeze(self.port.describe_processing(vendor_plan), context, "operation", (intent.step_id,)))

    def prepare_motion(self, effect_id, intent, context):
        self.device.get(context.device_id).require_motion()
        self.device.validate_ready(context)
        if self.legacy_method_selections is not None:
            self.legacy_method_selections.require_unbound(context.run_id)
        self.feedback.require_unit(context, "operation")
        motion = cast(MotionDevicePort, self.port)
        vendor_plan = self.prepare_vendor(motion.prepare_labware_move, intent.step_id, intent)
        description = motion.describe_labware_move(vendor_plan)
        from dataclasses import asdict
        description = {**description, "operation_kind": "labware_move", "motion_intent": asdict(intent)}
        return PreparedDevicePlan(effect_id, intent, context, vendor_plan,
            self.feedback.freeze(description, context, "operation", (intent.step_id,)))

    @property
    def method_compiler(self):
        # A driver can publish a compiler for this device layout. Older drivers
        # implement the optional preparation interface directly on their port.
        compiler = getattr(self.port, 'method_compiler', self.port)
        return compiler if callable(getattr(compiler, 'prepare_batch', None)) else None

    def prepare_batch(self, effect_id, intent, context, bindings):
        from .models import BatchDeviceExecutionPort
        port = cast(BatchDeviceExecutionPort, self.method_compiler)
        if not callable(getattr(port, 'prepare_batch', None)):
            raise ValueError('BATCH_DEVICE_UNSUPPORTED')
        self.device.validate_ready(context)
        self.feedback.require_unit(context, 'batch')
        self.validate_material(context, bindings)
        identities = tuple(op.intent.step_id for op in intent.operations)
        if (not identities or len(set(identities)) != len(identities)
                or len({op.effect_id for op in intent.operations}) != len(identities)):
            raise ValueError('BATCH_OPERATION_COVERAGE_INVALID')
        for op in intent.operations:
            if hasattr(op.intent, 'aliquots'):
                self.require_selection(op.intent, context)
        if self.legacy_method_selections is not None:
            self.legacy_method_selections.require_unbound(context.run_id)
        operations = intent.operations
        channel_batch = getattr(port,'prepare_channel_batch',None)
        channels = getattr(port,'describe_pipetting_channels',None)
        if callable(channel_batch) and callable(channels):
            from culsma_os.device_manager.instruments.pipetting.batching.planning import PipettingBatchPlanning
            capability = channels()
            batches = PipettingBatchPlanning().plan_operations(operations, capability['available'],
                select_head=capability.get('head96', False))
            vendor=self.prepare_vendor(channel_batch,intent.step_id,intent.step_id,operations,batches.as_dict())
        else:
            vendor = self.prepare_vendor(port.prepare_batch, intent.step_id, intent.step_id, operations)
        description = port.describe_batch(vendor)
        if description.get('member_step_ids') != list(identities):
            raise ValueError('BATCH_OPERATION_COVERAGE_INVALID')
        return PreparedDevicePlan(effect_id, intent, context, vendor,
            self.feedback.freeze(description, context, 'batch', identities))

    def execute(self, plan, permit, attempt_id):
        with self.dispatch_guard(permit, plan.context.run_id):
            if (
                permit.effect_id != plan.effect_id
                or permit.attempt_id != attempt_id
                or permit.resources != plan.context.resource_ids
            ):
                raise ValueError("DRIVER_PERMIT_MISMATCH")
            self.device.validate_ready(plan.context)
            self.feedback.validate_current(plan)
            return self.feedback.normalize(plan, self.receipt_mapper.map(
                plan, self.execute_observed(plan, attempt_id, lambda: self.port.execute(plan.vendor_plan, attempt_id))
            ))

    def execute_batch_stage(self, plan, permit, root, ordinal, stage_attempt_id):
        with self.dispatch_guard(permit, root.run_id):
            if (permit.effect_id != root.effect_id or permit.attempt_id != root.attempt_id
                    or plan.context.resource_ids != permit.resources or plan.context.run_id != root.run_id
                    or plan.effect_id != f'{root.effect_id}/stage/{ordinal}'
                    or plan.description.get('batch_parent') != root.effect_id):
                raise ValueError('BATCH_STAGE_PERMIT_MISMATCH')
            self.device.validate_ready(plan.context)
            self.feedback.validate_current(plan)
            receipt = self.execute_observed(plan, stage_attempt_id, lambda: self.port.execute(plan.vendor_plan, stage_attempt_id))
            return self.feedback.normalize(plan, self.receipt_mapper.map(plan, receipt))

    def execute_group_member(self, group, member, permit, group_attempt_id, member_attempt_id):
        with self.dispatch_guard(permit, group.context.run_id):
            if (permit.effect_id != group.effect_id or permit.attempt_id != group_attempt_id
                    or permit.resources != group.context.resource_ids
                    or member not in group.members or member.context != group.context):
                raise ValueError("DRIVER_GROUP_PERMIT_MISMATCH")
            self.device.validate_ready(member.context)
            self.feedback.validate_current(member)
            return self.feedback.normalize(member, self.receipt_mapper.map(member,
                self.execute_observed(member, member_attempt_id, lambda: self.port.execute(member.vendor_plan, member_attempt_id))))

    def execute_processing_round(self, group, member, permit, group_attempt_id, member_attempt_id):
        from dataclasses import replace
        covered = group.description['member_effect_ids']
        parent_id, _, phase = member.effect_id.rpartition('/')
        is_move = (member.description.get('operation_kind') == 'labware_move'
                   and parent_id in group.description.get('load_effect_ids', covered) and phase in ('load', 'unload'))
        expected_context = group.context
        if 'fill_effect_id' in member.description:
            approved = next((op for op in group.operations if op.effect_id == member.effect_id), None)
            if approved is None or approved.intent != member.intent:
                raise ValueError('DRIVER_GROUP_PERMIT_MISMATCH')
            expected_context = replace(group.context, expected_material=approved.expected_material)
        with self.dispatch_guard(permit, group.context.run_id):
            if (permit.effect_id != group.effect_id or permit.attempt_id != group_attempt_id
                    or permit.resources != group.context.resource_ids
                    or member.context != expected_context
                    or member.effect_id not in covered and not is_move):
                raise ValueError('DRIVER_GROUP_PERMIT_MISMATCH')
            self.device.validate_ready(member.context)
            self.feedback.validate_current(member)
            return self.feedback.normalize(member, self.receipt_mapper.map(
                member, self.execute_observed(member, member_attempt_id, lambda: self.port.execute(member.vendor_plan, member_attempt_id))))

    @property
    def supports_collective_execution(self):
        return getattr(self.port, "supports_collective_execution", False) is True

    def prepare_collective_group(self, effect_id, step_id, member_effect_ids, intents, context, bindings):
        from .models import PreparedTransferGroup
        from culsma_os.device_manager.instruments.pipetting.models import TransferGroupIntent
        self.device.validate_ready(context)
        self.validate_material(context, bindings)
        if self.legacy_method_selections is not None:
            self.legacy_method_selections.require_unbound(context.run_id)
        self.feedback.require_unit(context, "batch")
        for intent in intents:
            self.require_selection(intent, context)
        channel_prepare = getattr(self.port, 'prepare_channel_group', None)
        channel_capability = getattr(self.port, 'describe_pipetting_channels', None)
        with_material = getattr(self.port, "prepare_group_with_material", None)
        if callable(channel_prepare) and callable(channel_capability):
            from culsma_os.device_manager.instruments.pipetting.batching.planning import PipettingBatchPlanning
            capability = channel_capability()
            batches = PipettingBatchPlanning().plan_group(intents, capability['available'],
                select_head=capability.get('head96', False))
            vendor_plan = self.prepare_vendor(channel_prepare, step_id, step_id, intents, bindings,
                                             context.expected_material, batches.as_dict())
        elif callable(with_material):
            vendor_plan = self.prepare_vendor(with_material, step_id, step_id, intents, bindings, context.expected_material)
        else:
            vendor_plan = self.prepare_vendor(self.port.prepare_group, step_id, step_id, intents, bindings)
        description = self.port.describe_group(vendor_plan)
        if (description.get("member_step_ids") != [i.step_id for i in intents]
                or len(description.get("member_descriptions", [])) != len(intents)):
            raise ValueError("COLLECTIVE_PLAN_COVERAGE_INVALID")
        members = tuple(PreparedDevicePlan(identity, intent, context, None, member_description)
                        for identity, intent, member_description in
                        zip(member_effect_ids, intents, description["member_descriptions"]))
        waves = []
        if description.get("waves"):
            from .models import PreparedDeviceWave
            self.feedback.require_unit(context, "wave")
            specs = description["waves"]
            vendor_waves = self.port.wave_plans(vendor_plan)
            channel_capacity = self.device.get(context.device_id).transfer_channels
            flattened = [i for wave in specs for i in wave["member_step_ids"]]
            if (len(specs) != len(vendor_waves) or len(flattened) != len(members)
                    or len(set(flattened)) != len(members) or set(flattened) != {i.step_id for i in intents}
                    or len({wave["step_id"] for wave in specs}) != len(specs)
                    or any(not 1 <= len(wave["member_step_ids"]) <= channel_capacity for wave in specs)):
                raise ValueError("COLLECTIVE_WAVE_COVERAGE_INVALID")
            by_step = {m.intent.step_id: m for m in members}
            ordinal = {m.intent.step_id: i for i, m in enumerate(members)}
            requirements = {}
            for index, (spec, wave_plan) in enumerate(zip(specs, vendor_waves)):
                selected = tuple(by_step[i] for i in spec["member_step_ids"])
                if spec.get("semantic_ordinals") != [ordinal[i] for i in spec["member_step_ids"]]:
                    raise ValueError("COLLECTIVE_WAVE_ORDINAL_INVALID")
                try:
                    items = ConsumableContract.requirements(spec)
                except ValueError as error:
                    raise ValueError("COLLECTIVE_WAVE_RESOURCES_INVALID") from error
                for item in items:
                    requirements[item.resource_id] = requirements.get(item.resource_id, 0) + item.quantity
                waves.append(PreparedDeviceWave(f"{effect_id}/wave/{index}",
                    TransferGroupIntent(spec["step_id"], tuple(m.intent for m in selected)), context, selected,
                    self.feedback.freeze({**spec, "collective": True, "member_effect_ids": [m.effect_id for m in selected]},
                        context, "wave", tuple(m.intent.step_id for m in selected)), wave_plan))
            if requirements != ConsumableContract.quantities(ConsumableContract.requirements(description)):
                raise ValueError("COLLECTIVE_WAVE_RESOURCES_INVALID")
            description = {**description, "waves": [{**w.description, "effect_id": w.effect_id} for w in waves]}
        return PreparedTransferGroup(effect_id, TransferGroupIntent(step_id, intents), context, members,
            self.feedback.freeze({**description, "collective": True, "member_effect_ids": list(member_effect_ids)},
                context, "batch", tuple(i.step_id for i in intents)), vendor_plan, tuple(waves))

    def execute_collective_group(self, group, permit, attempt_id):
        with self.dispatch_guard(permit, group.context.run_id):
            if (permit.effect_id != group.effect_id or permit.attempt_id != attempt_id
                    or permit.resources != group.context.resource_ids or group.vendor_plan is None):
                raise ValueError("DRIVER_GROUP_PERMIT_MISMATCH")
            self.device.validate_ready(group.context)
            self.feedback.validate_current(group)
            receipt = self.feedback.normalize(group, self.receipt_mapper.map(group,
                self.execute_observed(group, attempt_id, lambda: self.port.execute_group(group.vendor_plan, attempt_id))))
            if receipt.outcome == "completed" and receipt.payload.get("member_step_ids") != [m.intent.step_id for m in group.members]:
                from dataclasses import replace
                return replace(receipt, outcome="unknown")
            return receipt

    def execute_group_wave(self, group, wave, permit, group_attempt_id, wave_attempt_id):
        with self.dispatch_guard(permit, group.context.run_id):
            if (permit.effect_id != group.effect_id or permit.attempt_id != group_attempt_id
                    or permit.resources != group.context.resource_ids or wave not in group.waves
                    or wave.context != group.context):
                raise ValueError("DRIVER_GROUP_WAVE_PERMIT_MISMATCH")
            self.device.validate_ready(group.context)
            self.feedback.validate_current(wave)
            receipt = self.feedback.normalize(wave, self.receipt_mapper.map(wave,
                self.execute_observed(wave, wave_attempt_id,
                    lambda: self.port.execute_group_wave(group.vendor_plan, wave.vendor_plan, wave_attempt_id))))
            if receipt.outcome == "completed" and receipt.payload.get("member_step_ids") != [m.intent.step_id for m in wave.members]:
                from dataclasses import replace
                return replace(receipt, outcome="unknown")
            return receipt

    @contextmanager
    def dispatch_guard(self, permit, run_id):
        from contextlib import nullcontext
        with self.reservations.permit_guard(permit, run_id) if self.reservations else nullcontext():
            if getattr(self, 'setup', None) is not None:
                self.setup.require_dispatch(run_id)
            yield

    def require_selection(self, intent, context):
        from culsma_os.device_manager.instruments.pipetting.interactors import PipettingCapabilityInteractor
        PipettingCapabilityInteractor().validate_intent(intent, self.device.get(context.device_id))

    def validate_material(self, context, bindings):
        validator = getattr(self.port, "validate_material", None)
        if callable(validator):
            validator(context.expected_material, bindings)

    def close(self):
        self.port.close()

    def cancel_attempt(self, attempt):
        from contextlib import nullcontext
        with self.reservations.run_guard(attempt.run_id) if self.reservations else nullcontext():
            self.device.require_session_configuration()
            current = self.device.get(attempt.context['device_id'])
            if (current.mode, current.configuration_revision) != (attempt.mode, attempt.context['configuration_revision']):
                raise ValueError('DEVICE_CONFIGURATION_STALE')
            cancel = getattr(self.port, 'cancel_attempt', None)
            if not callable(cancel):
                raise ValueError('DEVICE_CANCELLATION_UNSUPPORTED')
            return cancel(attempt.attempt_id, attempt.mode, attempt.context['description'])




class NormalizedReceiptInteractor:
    """Validate generic device feedback against the authorized plan identity."""

    def __init__(self, fault_mapper=None, fault_schema=1):
        negotiate = getattr(fault_mapper, 'with_fault_schema', None)
        self.fault_mapper = negotiate(fault_schema) if callable(negotiate) else fault_mapper
        self.reporter = DiagnosticReporter(self.fault_mapper)

    def preparation(self, error, operation_id):
        from .models import DevicePreparationError
        if self.fault_mapper is None:
            return error
        try:
            faults = DeviceFaultInteractor().validate(self.fault_mapper.preparation(error, operation_id))
        except Exception:
            faults, issues = (), ('preparation_fault_invalid',)
        else:
            issues = self.reporter.enrich(faults, OperationKind.DEVICE_PREPARE)
        return DevicePreparationError(getattr(error, 'code', 'DEVICE_PREPARATION_REJECTED'),
                                      str(error), faults, reporting_issues=issues)

    def map(self, plan, payload):
        from copy import deepcopy
        from .models import DeviceReceipt

        value = payload if isinstance(payload, dict) else {}
        details = deepcopy(value.get("payload", value))
        if not isinstance(details, dict):
            details = {}
        feedback = ConsumableContract.normalize(value, details)
        details = feedback.details
        matches = (
            value.get("mode") == plan.context.mode
            and value.get("configuration_revision")
            == plan.context.configuration_revision
            and value.get("step_id") == plan.intent.step_id
            and isinstance(value.get("payload"), dict)
            and feedback.valid
            and ("execution_status" not in value
                 or not isinstance(value.get("payload"), dict)
                 or "execution_status" not in value["payload"]
                 or value["execution_status"] == value["payload"]["execution_status"])
        )
        try:
            reported = ReceiptOutcome(value.get("outcome"))
        except ValueError:
            reported = None
        outcome = reported if matches and reported is not None else ReceiptOutcome.UNKNOWN
        if "execution_status" in value:
            details["execution_status"] = deepcopy(value["execution_status"])
        elif reported is None:
            details["execution_status"] = deepcopy(value.get("outcome", "unknown"))
        if matches:
            try:
                faults = DeviceFaultInteractor().validate(self.fault_mapper.normalize(value) if self.fault_mapper else details.get('faults', []))
                if faults:
                    allowed = {plan.intent.step_id, plan.effect_id}
                    allowed.update(operation.effect_id for operation in getattr(plan.intent,'operations',()))
                    if any(fault.get('operation_id') is not None and fault['operation_id'] not in allowed for fault in faults):
                        raise ValueError('DEVICE_FAULT_IDENTITY_INVALID')
                    for fault in faults:
                        if fault.get('schema') == 'culsma_device_fault_v2':
                            if fault['context'].get('device',plan.context.device_id) != plan.context.device_id:
                                raise ValueError('DEVICE_FAULT_IDENTITY_INVALID')
                            fault['context']['device'] = plan.context.device_id
                    if outcome is ReceiptOutcome.COMPLETED:
                        outcome = ReceiptOutcome.UNKNOWN
                    details['faults'] = list(faults)
            except Exception:
                outcome = ReceiptOutcome.UNKNOWN
                details['fault_contract_error'] = 'DEVICE_FAULT_INVALID'
                details.pop('faults', None)
        elif not matches:
            details.pop('faults', None)
        if (not matches or reported is not ReceiptOutcome.UNKNOWN or "fault_contract_error" in details):
            details.pop("restart_candidate", None)
        # Enrich only validated evidence after resolving identity and outcome.
        issues = self.reporter.enrich(details.get('faults', ()), OperationKind.DEVICE_EXECUTE)
        if issues:
            details['reporting_issues'] = list(issues)
        return DeviceReceipt(
            outcome,
            plan.context.mode,
            plan.intent.step_id,
            plan.context.configuration_revision,
            details,
            consumables=feedback.items,
        )


class DriverLoaderInteractor:
    def load_factory(self, name: str) -> DriverFactory:
        candidates = list(entry_points(group="culsma.drivers", name=name))
        if not candidates:
            raise DriverLoadError(
                f"DRIVER_NOT_INSTALLED: '{name}'; install its package in the same Python environment as culsma"
            )
        if len(candidates) != 1:
            raise DriverLoadError(
                f"DRIVER_NAME_CONFLICT: multiple installed drivers named '{name}'"
            )
        try:
            factory = candidates[0].load()()
        except Exception as error:
            raise DriverLoadError(f"DRIVER_LOAD_FAILED: '{name}': {error}") from error
        if not callable(getattr(factory, "open", None)):
            raise DriverLoadError(
                f"DRIVER_FACTORY_INVALID: '{name}' must provide open(context)"
            )
        return factory

    @contextmanager
    def open_session(self, name: str, context: DriverBuildContext) -> Iterator[Driver]:
        if name == "stub":
            if context.config_path is not None:
                raise DriverLoadError(
                    "DRIVER_CONFIG_UNSUPPORTED: builtin stub has no configuration file"
                )
            yield StubDriver(fail_ops=set(context.fail_ops))
            return
        if context.fail_ops:
            raise DriverLoadError(
                "DRIVER_OPTION_UNSUPPORTED: --fail-op is only supported by stub"
            )
        factory = self.load_factory(name)
        try:
            manager = factory.open(context)
            driver = manager.__enter__()
        except Exception as error:
            raise DriverLoadError(f"DRIVER_SETUP_FAILED: '{name}': {error}") from error
        try:
            if not all(
                callable(getattr(driver, method, None))
                for method in ("check", "execute")
            ):
                raise DriverLoadError(
                    f"DRIVER_INSTANCE_INVALID: '{name}' must implement check/execute"
                )
            yield driver
        except BaseException as error:
            manager.__exit__(type(error), error, error.__traceback__)
            raise
        else:
            manager.__exit__(None, None, None)


class FeedbackContractInteractor:
    """Bind completion claims to the authorized submitted unit, not log detail."""

    def __init__(self, device):
        self.device = device

    def capability(self, context):
        from culsma_os.device_manager.models import ExecutionFeedbackCapabilities
        value = self.device.get(context.device_id).feedback_capabilities
        if value is not None and not isinstance(value, ExecutionFeedbackCapabilities):
            raise ValueError("FEEDBACK_CAPABILITIES_INVALID")
        return value

    def require_unit(self, context, unit):
        capability = self.capability(context)
        if unit not in ("operation", "member", "batch", "wave") or (capability is not None and unit not in capability.completion_units):
            raise ValueError("FEEDBACK_UNIT_UNSUPPORTED")

    def freeze(self, description, context, unit, step_ids):
        from dataclasses import asdict
        self.require_unit(context, unit)
        capability = self.capability(context)
        return {**description, "feedback_contract": {
            "schema": "culsma_feedback_contract_v1",
            "capabilities": asdict(capability) if capability is not None else None,
            "completion_unit": unit, "covered_step_ids": list(step_ids),
        }}

    def validate_current(self, plan):
        from dataclasses import asdict
        contract = plan.description.get("feedback_contract")
        capability = self.capability(plan.context)
        if contract is None:
            if capability is not None:
                raise ValueError("FEEDBACK_CONTRACT_STALE")
            return  # Legacy manually constructed plan, no finer-grained claims.
        current = asdict(capability) if capability is not None else None
        if contract["capabilities"] != current:
            raise ValueError("FEEDBACK_CONTRACT_STALE")
        self.require_unit(plan.context, contract["completion_unit"])

    def normalize(self, plan, receipt):
        from copy import deepcopy
        from dataclasses import replace
        contract = plan.description.get("feedback_contract", {
            "capabilities": None, "completion_unit": "operation",
            "covered_step_ids": [plan.intent.step_id],
        })
        payload = deepcopy(receipt.payload)
        status = payload.get("execution_status", receipt.outcome)
        reason = None
        if status not in ("completed", "rejected", "unknown", "prepared", "not_submitted",
                          "submitted", "accepted", "running") or status != receipt.outcome:
            reason = "FEEDBACK_STATUS_INVALID"
        if payload.get("completion_unit", contract["completion_unit"]) != contract["completion_unit"]:
            reason = "FEEDBACK_UNIT_MISMATCH"
        if payload.get("covered_step_ids", contract["covered_step_ids"]) != contract["covered_step_ids"]:
            reason = "FEEDBACK_COVERAGE_INVALID"
        if reason:
            payload.pop("restart_candidate", None)
        payload["os_feedback"] = {
            "execution_status": status,
            "completion_unit": contract["completion_unit"],
            "covered_step_ids": list(contract["covered_step_ids"]),
            "capabilities_declared": contract["capabilities"] is not None,
            "diagnostic": reason,
        }
        return replace(receipt, outcome="unknown" if reason else receipt.outcome, payload=payload)


class DriverProfileInteractor:
    """Optional configuration capability on installed driver factories."""
    def __init__(self, candidates=None, configuration_candidates=None):
        self.candidates = candidates
        self.configuration_candidates = configuration_candidates

    def discover(self):
        candidates = self.candidates if self.candidates is not None else entry_points(group='culsma.drivers')
        profiles, unavailable = {}, []
        for candidate in candidates:
            try:
                factory = candidate.load()()
                capability = getattr(factory,'configuration_profile',None)
                if not callable(capability):
                    continue
                if candidate.name in profiles:
                    raise ValueError('PROFILE_NAME_CONFLICT')
                profiles[candidate.name] = capability()
            except Exception:
                unavailable.append(candidate.name)
        # Offline configuration plugins need not pretend to be executable drivers.
        standalone = (self.configuration_candidates if self.configuration_candidates is not None
                      else entry_points(group='culsma.configuration_profiles') if self.candidates is None else ())
        for candidate in standalone:
            try:
                if candidate.name in profiles:
                    raise ValueError('PROFILE_NAME_CONFLICT')
                profiles[candidate.name] = candidate.load()()
            except Exception:
                unavailable.append(candidate.name)
        # Device factories may also publish their full offline configuration profile.
        if self.candidates is None:
            for candidate in entry_points(group='culsma.os_devices'):
                try:
                    factory = candidate.load()()
                    capability = getattr(factory, 'configuration_profile', None)
                    if callable(capability):
                        if candidate.name in profiles:
                            raise ValueError('PROFILE_NAME_CONFLICT')
                        profiles[candidate.name] = capability()
                except Exception:
                    unavailable.append(candidate.name)
        for name in unavailable:
            profiles.pop(name,None)
        return profiles, tuple(unavailable)


class DeviceFaultInteractor:
    codes = frozenset({'TIP_UNAVAILABLE', 'LIQUID_INSUFFICIENT', 'LIQUID_NOT_DETECTED',
                       'DEVICE_NOT_READY', 'COMMUNICATION_LOST', 'DEVICE_ERROR'})

    def validate(self, values):
        from dataclasses import asdict
        from .models import DeviceFault
        if not isinstance(values, (list, tuple)):
            raise ValueError('DEVICE_FAULT_INVALID')
        result = []
        for value in values:
            if not isinstance(value, dict):
                raise ValueError('DEVICE_FAULT_INVALID')
            try:
                fault = DeviceFault(**value)
            except TypeError as error:
                raise ValueError('DEVICE_FAULT_INVALID') from error
            if (fault.code not in self.codes or fault.source not in {'simulation', 'device', 'driver'}
                    or fault.execution_state not in {'not_started', 'partial', 'unknown'}
                    or any(v is not None and (not isinstance(v, str) or not v) for v in (fault.operation_id, fault.location))
                    or not isinstance(fault.native_details, dict)):
                raise ValueError('DEVICE_FAULT_INVALID')
            self.validate_detail(fault)
            record = asdict(fault)
            if fault.schema == 'culsma_device_fault_v1':
                for key in ('schema', 'reason', 'basis', 'context', 'stop_observation'):
                    record.pop(key)
            result.append(record)
        return tuple(result)


    def validate_detail(self, fault):
        import re
        from math import isfinite
        from .models import DeviceFaultContext, DeviceStopObservation
        if fault.schema == 'culsma_device_fault_v1':
            if fault.reason is not None or fault.basis is not None or fault.context or fault.stop_observation:
                raise ValueError('DEVICE_FAULT_INVALID')
            return
        if (fault.schema != 'culsma_device_fault_v2'
                or not isinstance(fault.reason, str)
                or not re.fullmatch(r'[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*){2,7}', fault.reason)
                or fault.basis not in {'declared_configuration','model_state','device_feedback','trace_replay','injected'}
                or not isinstance(fault.context, dict) or not isinstance(fault.stop_observation, dict)):
            raise ValueError('DEVICE_FAULT_INVALID')
        try:
            context = DeviceFaultContext(**fault.context)
            stop = DeviceStopObservation(**fault.stop_observation)
        except TypeError as error:
            raise ValueError('DEVICE_FAULT_INVALID') from error
        for key in ('device','module','channel','planned_location','reported_location','unit'):
            value = getattr(context, key)
            if value is not None and (not isinstance(value, str) or not value or len(value) > 256):
                raise ValueError('DEVICE_FAULT_INVALID')
        for value in (context.requested, context.available):
            if value is not None and (type(value) not in (int,float) or not isfinite(value) or value < 0 or not context.unit):
                raise ValueError('DEVICE_FAULT_INVALID')
        if context.reported_location and fault.basis != 'device_feedback':
            raise ValueError('DEVICE_FAULT_INVALID')
        if (stop.state not in {'unknown','confirmed_stopped'}
                or any(v is not None and (not isinstance(v,str) or not v or len(v)>256) for v in (stop.scope,stop.evidence_ref))
                or (stop.state == 'confirmed_stopped' and (fault.source == 'simulation'
                    or fault.basis != 'device_feedback' or not stop.scope or not stop.evidence_ref))):
            raise ValueError('DEVICE_FAULT_INVALID')


class DriverInstrumentMethodInteractor:
    """Discover an offline method factory without opening a device session."""
    def __init__(self, candidates=None):
        self.candidates = candidates

    def for_configuration(self, driver, configuration, revision):
        from culsma_os.device_manager.instruments.models import ModuleProfileError
        candidates = self.candidates if self.candidates is not None else entry_points(group='culsma.os_devices')
        matches = [candidate for candidate in candidates if candidate.name == driver]
        if len(matches) != 1:
            raise ModuleProfileError('PROFILE_DRIVER_UNAVAILABLE')
        factory = matches[0].load()
        build = getattr(factory, 'build_instrument_methods', None)
        if not callable(build):
            raise ModuleProfileError('INSTRUMENT_PROFILES_UNSUPPORTED')
        try:
            return build(configuration, revision, revision)
        except ModuleProfileError:
            raise
        except (ValueError, KeyError, TypeError) as error:
            raise ModuleProfileError('PROFILE_CONFIGURATION_INVALID') from error
