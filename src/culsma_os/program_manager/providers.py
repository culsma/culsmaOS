"""Compose isolated preparation checks from the same execution planners."""
import sqlite3
from types import SimpleNamespace
from culsma_os.device_manager.interactors import DeviceInteractor
from culsma_os.device_manager.repository import SqliteDeviceRepository
from culsma_os.program_manager.placement.preview import WorkspacePreview
from culsma_os.device_manager.instruments.providers import InstrumentPreparationFactory
from culsma_os.scheduler.conditions import ProcessingConditionProjectionInteractor
from .interactors.transfer_preparation import TransferPreparationInteractor
from .interactors.transfer_intents import CentrifugeTransferInteractor, MagneticTransferInteractor
from .interactors.processing_preparation import ProcessingPreparationInteractor
from .interactors.preflight import ProgramPreflightInteractor


class ProgramPreviewScopeFactory:
    def build(self, snapshot, catalogue, loading, positions, *, transfer_assessor=None):
        connection = sqlite3.connect(':memory:')
        space, motion = WorkspacePreview.build(connection, snapshot, catalogue, loading, positions)
        device = DeviceInteractor(SqliteDeviceRepository(connection), None, snapshot)
        transfer = TransferPreparationInteractor(space, device, None, snapshot.device_id,
            (CentrifugeTransferInteractor(), MagneticTransferInteractor()),
            preparation=InstrumentPreparationFactory.build_pipetting(), transfer_assessor=transfer_assessor)
        processing = ProcessingPreparationInteractor(space, device, None, snapshot.device_id,
            devices=InstrumentPreparationFactory.build_processing(motion=motion.placement))
        preflight = ProgramPreflightInteractor(space, snapshot,
            {'Mutation': transfer, 'env_hold': processing, 'agit': processing, 'sep': processing, 'frac': processing},
            motion=motion, conditions=ProcessingConditionProjectionInteractor(processing, space, snapshot, motion.placement))
        return SimpleNamespace(preflight=preflight, close=connection.close)
