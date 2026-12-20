"""Loading uses declarations; derived fractions require an explicit physical mapping."""
from copy import deepcopy
import pytest
from culsma_os.program_manager.interactors.compilation import CompilationInteractor
from culsma_os.lifecycle_manager.run.language import LanguageExecution
from culsma_os.program_manager.interactors.setup_requirements import SetupRequirementsInteractor,SetupRequirementsError

@pytest.mark.parametrize('keep',['pellet','supernatant'])
def test_named_separation_parts_are_not_misreported_as_external_initial_containers(tmp_path,keep):
    source='''let s=tube(capacity=5000uL,load=[content(kind=formulation,type=buffer,code="BUFFER"):100uL]);
let waste=tube(capacity=5000uL);
let parts=sep(sample=s,program=centrifuge_program(drive=300g,keep_source="KEEP"));
waste << [parts[0]];return s;'''.replace('KEEP',keep)
    path=tmp_path/'bound-separation.culs';path.write_text(source)
    compiled=CompilationInteractor().compile([path]);host=LanguageExecution()
    checkpoint=host.create(compiled.plan,compiled.state,'inspect')
    before=host.codec.dumps(deepcopy(compiled.state))
    with pytest.raises(SetupRequirementsError,match='SETUP_SEPARATION_OUTPUT_MAPPING_REQUIRED') as rejected:
        SetupRequirementsInteractor(host.codec).inspect(checkpoint)
    diagnostic=rejected.value.diagnostics[0]
    assert diagnostic['basis']=='language_projection' and not diagnostic['physical_observation']
    assert len(diagnostic['items'])==1
    item=diagnostic['items'][0]
    assert item['program_kind']=='centrifuge_program'
    assert item['source_container_id']!=item['container_id']
    assert item['producer_step_id'] and item['part'] in {'0','1'}
    assert host.codec.dumps(compiled.state)==before
    assert host.decode_checkpoint(checkpoint)['confirmed']==[]


@pytest.mark.parametrize('physical_kind', ['tube', 'well'])
def test_generic_declarations_project_plan_and_bind_without_changing_language_kind(tmp_path, physical_kind):
    import sqlite3
    from culsma_os.program_manager.placement.loading_plan import WorkspacePlanningInteractor
    from culsma_os.program_manager.placement.address_bindings import WorkspaceAddressBindings
    from culsma_os.system.layout.models import WorkspaceAddress
    from culsma_os.program_manager.repositories.address_bindings import SqliteSpaceRepository
    from culsma_os.program_manager.interactors.setup_requirements import SetupDeclarationProjectionInteractor
    source = tmp_path / 'generic.culs'
    source.write_text('''let buffer = container(capacity=20mL,
        load=[content(kind=formulation, type=buffer, code="BUFFER"):10mL]);
        let waste = container(capacity=20mL); return [buffer, waste];''')
    compiled = CompilationInteractor().compile([source])
    host = LanguageExecution()
    checkpoint = host.create(compiled.plan, compiled.state, 'generic')
    demands = SetupRequirementsInteractor(host.codec).inspect(checkpoint)
    assert [d['kind'] for d in demands] == ['container', 'container']
    assert [d['capacity_uL'] for d in demands] == [20000, 20000]
    assert [d['initial_volume_uL'] for d in demands] == [10000, 0]
    locations = [{'labware': 'vessels', 'well': str(i), 'kinds': [physical_kind],
                  'capacity_uL': 25000} for i in (1, 2)]
    layout = WorkspacePlanningInteractor().plan(demands,
        {'schema': 'culsma_workspace_catalogue_v1', 'locations': locations})
    data = host.decode_checkpoint(checkpoint)
    projection = deepcopy(data['initial_state'])
    from culsma.runtime.executor import run
    from culsma_os.driver_framework.adapters.semantic import LanguageActionAdapter
    effects = SetupDeclarationProjectionInteractor(data, host.codec)
    result = run(data['plan'], LanguageActionAdapter(effects), projection)
    assert result.ok and result.state is not projection
    assert projection == data['initial_state']
    assert result.state.artifacts['projection_only'] is True
    material = result.state.artifacts['material_state']
    before = deepcopy(material)
    space = WorkspaceAddressBindings(SqliteSpaceRepository(sqlite3.connect(':memory:')),
        {key: WorkspaceAddress(**value) for key, value in layout['bindings'].items()},
        {('vessels', str(i)): 25000 for i in (1, 2)})
    snapshot = space.bind('generic', material)
    assert len(snapshot.bindings) == 2
    assert space.get('generic') == snapshot
    assert material == before
    assert all(c['metadata'].get('kind') is None for c in material['containers'].values())
    assert all(b.carrier_id is None for b in snapshot.bindings)


def test_standalone_well_has_actionable_loading_diagnostic(tmp_path):
    source = tmp_path / 'standalone.culs'
    source.write_text('let sample=well(capacity=2000uL,load=[content(kind=formulation,type=buffer,code="BUFFER"):100uL]); return sample;')
    compiled = CompilationInteractor().compile([source])
    host = LanguageExecution()
    checkpoint = host.create(compiled.plan, compiled.state, 'standalone')
    with pytest.raises(SetupRequirementsError, match='SETUP_WELL_DECLARATION_REQUIRED') as error:
        SetupRequirementsInteractor(host.codec).inspect(checkpoint)
    diagnostic, = error.value.diagnostics
    assert diagnostic['items'][0]['allocation_id']
    assert 'container(...)' in diagnostic['action']
    assert not diagnostic['physical_observation']
    assert host.codec.loads(checkpoint)['confirmed'] == []
