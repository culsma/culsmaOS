class StationPathInteractor:
    def database_path(self, context):
        import os
        from pathlib import Path
        from hashlib import sha256
        station_id = context.station_id or os.environ.get('CULSMA_OS_STATION_ID', 'local')
        station_root = context.station_root or Path(os.environ.get(
            'CULSMA_OS_STATION_ROOT', str(Path.home() / '.local/state/culsma-os/stations')))
        return station_root / (sha256(station_id.encode()).hexdigest() + '.sqlite3')

    def device_state_directory(self, context):
        from hashlib import sha256
        path = self.database_path(context)
        return path.parent / (path.stem + '-devices') / sha256(context.driver_name.encode()).hexdigest()
