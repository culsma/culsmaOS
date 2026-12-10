"""Shared Hamilton operator preparation fixture; never executes vendor hardware."""
from culsma_os.bootstrap import OSApplicationFactory
from culsma_os.program_manager.models import RunRequest
from tests.support.integration.hamilton import HamiltonOperationTestBackend


class SetupFixture:
    @staticmethod
    def app(context, backend=None):
        from culsma_driver_hamilton.integrations.culsma_os.providers import HamiltonOSDeviceFactory
        return OSApplicationFactory(session_factories={'hamilton-agent': HamiltonOSDeviceFactory(
            backend_factory=backend or HamiltonOperationTestBackend())}).build(context)

    @staticmethod
    def submit(app, compiled):
        app.client.start()
        run_id = app.client.submit_run(RunRequest(compiled.plan, compiled.state))
        return run_id, app.client.setup_plan(run_id)

    @staticmethod
    def small_water(context):
        import json
        from culsma_os.program_manager.interactors.compilation import CompilationInteractor
        raw = json.loads(context.config_path.read_text())
        raw['bindings'] = {}
        raw['well_positions'] = {'destination_plate':{'A4':'25'}}
        raw['layout']['labware']['source_vessel']['site'] = '4'
        raw['layout']['labware']['tips']['model'] = 'TIP_50ulF_L.rck'
        raw['execution']['channel'].update(min_volume_uL=1, max_volume_uL=1000)
        raw['execution']['tip_methods'] = {'TIP_50ulF_L.rck':{
            'min_volume_uL':1, 'max_volume_uL':50, 'liquid_class':'Tip_50ulFilter_Water_DispenseJet_Empty'}}
        raw['execution']['tips']['available_positions'] = [str(i) for i in range(3,97)]
        raw['execution']['tips']['selection_positions'] = ['65','66']
        context.config_path.write_text(json.dumps(raw))
        source = context.config_path.parent/'small-water.culs'
        source.write_text('let stock=tube(capacity=60mL,load=[content(kind=formulation,type=buffer,code="WATER"):5uL]);'
            'let p=plate(format="96well",capacity=2000uL); let target=p[A4]; target << [stock:5uL];')
        return CompilationInteractor().compile([source])
