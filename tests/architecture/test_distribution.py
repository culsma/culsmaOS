"""The source preview has explicit dependency and source-data ownership."""
from hashlib import sha256
import json
import tomllib

import pytest

from tests.support.paths import ROOT


class TestDistribution:
    def test_current_dependency_range_keeps_the_verified_preview_snapshot(self):
        project=tomllib.loads((ROOT/'pyproject.toml').read_text())['project']
        contract=json.loads((ROOT/'tools/distribution/manifest.json').read_text())
        core,simulator=contract['sources']['core'],contract['sources']['simulator']
        assert project['dependencies'] == ['culsma>=1.0.13.dev0,<1.1', 'packaging>=24,<27']
        # The immutable 0.2.0 preview manifest remains provenance, not today's package pin.
        simulator_pin, = [line for line in (ROOT/'requirements/release-downloads.txt').read_text().splitlines()
                          if line.startswith(('culsma-opentrons-simulator @ ', 'culsma-opentrons-simulator=='))]
        assert project['optional-dependencies']['simulator'] == [simulator_pin]
        lock = json.loads((ROOT/'tools/desktop/dependencies-lock.json').read_text())
        driver, = (r for r in lock['environments']['simulator'] if r['name'] == 'culsma-opentrons-simulator')
        requirement = f"{driver['name']}=={driver['version']}"
        assert simulator_pin == requirement or simulator_pin.endswith(
            f"culsma_opentrons_simulator-{driver['version']}-py3-none-any.whl#sha256={driver['sha256']}")
        assert f"{requirement} --hash=sha256:{driver['sha256']}" in (
            ROOT/'tools/desktop/simulator-requirements.txt').read_text().splitlines()
        assert core['artifact_version'] == '1.0.10'
        assert core['source_version'] == core['artifact_version']
        assert core['source_tag'] == 'v1.0.10'
        assert len(core['revision']) == 40
        assert len(core['artifact_sha256']) == 64

    def test_console_names_remain_owned_by_each_package(self):
        project=tomllib.loads((ROOT/'pyproject.toml').read_text())['project']
        assert set(project['scripts'])=={'culsma-os'}
        assert not project.get('entry-points', {}).get('culsma.program_executors', {})

    def test_simulator_fixtures_are_fixed_and_owned_by_this_suite(self):
        fixture=ROOT/'tests/fixtures/driver_framework/opentrons'
        manifest=json.loads((fixture/'provenance.json').read_text())
        assert len(manifest['files'])==17
        for entry in manifest['files']:
            assert sha256((ROOT/entry['path']).read_bytes()).hexdigest()==entry['sha256']
        source=(ROOT/'tests/support/integration/cli_simulator.py').read_text()
        assert 'culsma_opentrons.__file__' not in source


class TestDistributionAudit:
    def archives(self, tmp_path, problem=None):
        import io
        import tarfile
        import zipfile
        directory=tmp_path/'dist';directory.mkdir()
        contract=json.loads((ROOT/'tools/distribution/manifest.json').read_text())
        requirement = 'culsma==1.0.8' if problem == 'dependency' else 'culsma<1.1,>=1.0.13.dev0'
        console='culsma' if problem=='console' else 'culsma-os'
        entries=f'[console_scripts]\n{console} = culsma_os.cli:CulsmaOSCLI.main\n'
        if problem=='vendor-handoff':
            entries+='[culsma.program_executors]\nos-opentrons-simulator = culsma_opentrons.integrations.culsma_os.providers:OpentronsProgramExecutorFactory\n'
        if problem=='executor-collision':
            entries+='[culsma.program_executors]\nopentrons-simulator = culsma_os.bootstrap:LanguageProgramExecutorFactory\n'
        metadata=f'Name: culsma-os\nVersion: 0.1.0\nRequires-Dist: {requirement}\nRequires-Dist: packaging>=24,<27\n'
        with zipfile.ZipFile(directory/'culsma_os-0.1.0-py3-none-any.whl','w') as archive:
            archive.writestr('culsma_os-0.1.0.dist-info/METADATA',metadata)
            archive.writestr('culsma_os-0.1.0.dist-info/entry_points.txt',entries)
            archive.writestr('culsma_os/__init__.py','"""Runtime."""\n')
            if problem == 'stale-wheel':
                archive.writestr('culsma_os/device_manager/layout/placement.py', '')
            if problem == 'console-assets':
                archive.writestr('culsma_os/console/__init__.py', '')
        import importlib.util
        spec=importlib.util.spec_from_file_location('distribution_audit',ROOT/'tools/check_distribution.py')
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        with tarfile.open(directory/'culsma_os-0.1.0.tar.gz','w:gz') as archive:
            prefix=tarfile.TarInfo('culsma_os-0.1.0');prefix.type=tarfile.DIRTYPE;archive.addfile(prefix)
            for name in (*module.DistributionAudit.required_inputs,'src/culsma_os/__init__.py'):
                if problem=='input' and name=='tests/conftest.py':continue
                payload=(ROOT/name).read_bytes() if (ROOT/name).is_file() else b''
                if name=='src/culsma_os/__init__.py':payload=b'changed' if problem=='code' else b'"""Runtime."""\n'
                entry=tarfile.TarInfo('culsma_os-0.1.0/'+name);entry.size=len(payload);archive.addfile(entry,io.BytesIO(payload))
            if problem == 'missing-module':
                archive.addfile(tarfile.TarInfo('culsma_os-0.1.0/src/culsma_os/system/layout/placement.py'))
            if problem=='state':
                entry=tarfile.TarInfo('culsma_os-0.1.0/run-artifacts/private.json');entry.size=2;archive.addfile(entry,io.BytesIO(b'{}'))
            internal_paths = {
                'design': 'docs/module/internal_class_diagram.mmd',
                'rendered-design': 'diagrams/modules/internal-classes.svg',
                'evidence': 'docs/evidence/check-20261018.json',
                'contract': 'docs/contracts/private-contract.json',
                'archive': 'docs/archive/preparation.json',
                'release-plan': 'docs/release/readiness.json',
                'dated-doc': 'docs/check-20261018.json',
            }
            if problem in internal_paths:
                name = internal_paths[problem]
                entry=tarfile.TarInfo('culsma_os-0.1.0/'+name)
                payload=b'internal review artifact';entry.size=len(payload)
                archive.addfile(entry,io.BytesIO(payload))
        return module.DistributionAudit(),directory

    def test_valid_archives_do_not_import_runtime_dependencies(self,tmp_path):
        audit,directory=self.archives(tmp_path)
        result=audit.inspect(directory)
        assert result['status']=='passed' and result['runtime_imported'] is False
        assert result['runtime_files_identical']==1

    def test_dependency_normalization_preserves_constraints(self, tmp_path):
        audit, _ = self.archives(tmp_path)
        assert audit.normalize_dependency('Culsma >=1.0.10, <1.1') == audit.normalize_dependency('culsma<1.1,>=1.0.10')
        assert audit.normalize_dependency('culsma==1.0.10') != audit.normalize_dependency('culsma>=1.0.10,<1.1')
        with pytest.raises(ValueError, match='DEPENDENCY_CONTRACT_INVALID'):
            audit.normalize_dependency('')

    def test_missing_artifacts_reject(self,tmp_path):
        import pytest
        audit,directory=self.archives(tmp_path)
        next(directory.glob('*.whl')).unlink()
        with pytest.raises(ValueError,match='DISTRIBUTION_ARTIFACTS_REQUIRED'):
            audit.inspect(directory)

    @pytest.mark.parametrize('problem,diagnostic', [
        ('stale-wheel','CODE_MISMATCH'), ('missing-module','CODE_MISMATCH'),
        ('executor-collision','EXECUTOR_OWNERSHIP_INVALID'),('console','CONSOLE_OWNERSHIP_INVALID'),('vendor-handoff','EXECUTOR_OWNERSHIP_INVALID'),
        ('input','SOURCE_INPUT_MISSING'),('state','LOCAL_STATE_INCLUDED'),
        ('code','CODE_MISMATCH'),('dependency','DEPENDENCY_CONTRACT_INVALID'),
        ('design','INTERNAL_DESIGN_INCLUDED'),('rendered-design','INTERNAL_DESIGN_INCLUDED'),
        ('evidence','INTERNAL_DESIGN_INCLUDED'),('contract','INTERNAL_DESIGN_INCLUDED'),
        ('archive','INTERNAL_DESIGN_INCLUDED'),('release-plan','INTERNAL_DESIGN_INCLUDED'),
        ('dated-doc','INTERNAL_DESIGN_INCLUDED'),('console-assets','CONSOLE_ASSET_MISSING')])
    def test_archive_contract_failures(self,tmp_path,problem,diagnostic):
        audit,directory=self.archives(tmp_path,problem)
        with pytest.raises(ValueError,match='DISTRIBUTION_'+diagnostic):
            audit.inspect(directory)
