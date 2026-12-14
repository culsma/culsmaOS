"""One station placement ledger across separate program stores and artifact directories."""

from dataclasses import replace
from pathlib import Path
import json
import shutil
import sqlite3
import pytest
from culsma.runtime.state import init_state
from culsma_os.bootstrap import OSApplicationFactory
from culsma_os.program_manager.models import RunRequest
from culsma_os.system.state.storage.connections import StationPathInteractor
from tests.support.integration.resident_docking import opentrons_motion_database
from tests.support.workspace_manager.labware_motion import MotionFixture


class StationFixture:
    def query(self, context):
        return OSApplicationFactory().build_device_inspector(context).execute()

    def second(self, directory, context):
        return replace(context, database_path=directory/'second.sqlite3', artifacts_dir=directory/'second-artifacts')

    def emulate_legacy_store(self, context):
        store = OSApplicationFactory().inspection_store(context)
        legacy = store.legacy_simulation
        legacy.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(context.database_path) as db, sqlite3.connect(legacy) as old:
            for table, fields in (
                ('os_labware_positions', 'device_id,configuration_revision,revision,positions'),
                ('os_motion_registrations', 'effect_id,record'),
                ('os_station_motion_intents', 'effect_id,device_id,record'),
            ):
                old.execute(f'CREATE TABLE {table}({fields})')
                rows = db.execute(f'SELECT {fields} FROM {table}').fetchall()
                old.executemany(f'INSERT INTO {table} VALUES('+','.join('?' for _ in fields.split(','))+')', rows)
                db.execute(f'DELETE FROM {table}')
            db.execute('DELETE FROM os_state_imports WHERE environment=?', (store.scope.partition,))
        return legacy
