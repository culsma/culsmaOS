from copy import deepcopy
from types import SimpleNamespace
from culsma_os.device_manager.instruments.pipetting.material import source_material_types
from culsma_os.program_manager.interactors.compilation import CompilationInteractor
from culsma_os.lifecycle_manager.run.language import LanguageExecution
from culsma_os.program_manager.interactors.transfer_preparation import TransferPreparationInteractor


def test_selected_fraction_excludes_absent_components_and_preserves_input():
    state={'content_registry':{'blood':{'content_type':'whole_blood'},'beads':{'content_type':'beads'},'buffer':{'content_type':'buffer'}}}
    part={'component_entries':[{'content_ref':'blood','amount':160},{'content_ref':'beads','amount':0},{'content_ref':'buffer','amount':160}]}
    before=deepcopy((state,part))
    assert source_material_types(state,part)==('buffer','whole_blood')
    assert (state,part)==before
    assert source_material_types(state,{'components':{'blood':20,'beads':0}})==('whole_blood',)


def test_actual_culs_blood_transfer_and_mix_carry_types(tmp_path):
    for statement in ('target << [source:40uL];','source << [source:30uL];'):
        path=tmp_path/'blood.culs'
        path.write_text('let source=tube(capacity=2mL,load=[content(kind=ContentKind.BIO_FLUID,type=ContentType.WHOLE_BLOOD,code="anything"):220uL]);let target=tube(capacity=2mL);'+statement)
        compiled=CompilationInteractor().compile([path]);host=LanguageExecution()
        pending=host.get_pending_action(host.prepare_next_action(host.create(compiled.plan,compiled.state,'test')))
        device=SimpleNamespace(transfer_selection_capabilities=('pipette_mix',))
        owner=TransferPreparationInteractor(None,SimpleNamespace(get=lambda _:device),None,'test',preparation=SimpleNamespace(require_supported=lambda *args:None))
        intent=owner.resolve_execution(pending).intent
        assert intent.aliquots[0].material_types==('whole_blood',)
