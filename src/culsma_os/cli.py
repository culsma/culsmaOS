"""OS command adapter, separately owned from the language CLI."""

import argparse
import json
from pathlib import Path
from culsma.cli import (
    format_terminal_result,
    format_batch_terminal_result,
    write_run_artifacts,
)
from culsma_os.program_manager.models import CommandRequest, RunControlRequest, HostBuildContext
from culsma_os.driver_framework.models import DriverLoadError
from culsma_os.bootstrap import OSApplicationFactory
from culsma_os.remote_access.models import RemoteConnectionMode


class CulsmaOSCLI:
    @staticmethod
    def main(argv=None):
        parser = argparse.ArgumentParser(prog="culsma-os")
        commands = parser.add_subparsers(dest="command", required=True)
        for command in ("run", "driver-run"):
            run = commands.add_parser(
                command,
                help=(
                    "Run once and exit"
                    if command == "run"
                    else "Direct driver diagnostic execution"
                ),
            )
            run.add_argument("inputs", nargs="+", type=Path)
            run.add_argument(
                "--driver",
                default="opentrons-simulator" if command == "run" else "stub",
            )
            run.add_argument("--driver-config", type=Path)
            run.add_argument("--workspace-config", type=Path)
            run.add_argument("--host-db", type=Path)
            run.add_argument("--station-id")
            run.add_argument(
                "--artifacts-dir", type=Path, default=Path("run-artifacts")
            )
            run.add_argument("--material-state", type=Path)
            run.add_argument("--inventory-check", type=Path)
            run.add_argument("--library-root", action="append", type=Path, default=[])
            run.add_argument("--fail-op", action="append", default=[])
        for action in ("resume", "pause", "cancel", "status"):
            control = commands.add_parser(action, help=f"{action.title()} a saved OS run")
            control.add_argument("run_id")
            if action == "status":
                control.add_argument("--report", action="store_true",
                                     help="Include the detailed run report (already included with --socket)")
            target = control.add_mutually_exclusive_group(required=True)
            target.add_argument("--host-db", type=Path)
            target.add_argument("--socket", type=Path)
            control.add_argument("--driver", default="opentrons-simulator")
            control.add_argument("--driver-config", type=Path)
            control.add_argument("--workspace-config", type=Path)
            control.add_argument("--artifacts-dir", type=Path, default=Path("run-artifacts"))
            control.add_argument("--station-id")
        setup = commands.add_parser('setup', help='Inspect and confirm a saved run loading plan')
        setup.add_argument('run_id')
        setup.add_argument('--action', choices=['show','revise','begin','confirm','status'], default='show')
        setup_target = setup.add_mutually_exclusive_group(required=True)
        setup_target.add_argument('--host-db', type=Path)
        setup_target.add_argument('--socket', type=Path)
        setup.add_argument('--request-id')
        setup.add_argument('--driver', default='hamilton-venus')
        setup.add_argument('--driver-config', type=Path)
        setup.add_argument('--station-id')
        setup.add_argument('--artifacts-dir', type=Path, default=Path('run-artifacts'))
        setup.add_argument('--fingerprint')
        setup.add_argument('--preferences', type=json.loads)
        setup.add_argument('--acknowledge', action='store_true')
        serve = commands.add_parser("serve", help="Start the persistent local OS host")
        serve.add_argument("--socket", type=Path, required=True)
        serve.add_argument("--host-db", type=Path, required=True)
        serve.add_argument("--driver", default="opentrons-simulator")
        serve.add_argument("--driver-config", type=Path)
        serve.add_argument("--workspace-config", type=Path)
        serve.add_argument("--station-id")
        serve.add_argument("--artifacts-dir", type=Path, default=Path("run-artifacts"))
        submit = commands.add_parser("submit", help="Submit to an existing host and return a run ID")
        submit.add_argument("source", type=Path)
        submit.add_argument("--socket", type=Path, required=True)
        submit.add_argument("--material-state", type=Path)
        submit.add_argument("--library-root", action="append", type=Path, default=[])
        submit.add_argument("--request-id")
        for action in ("runs", "host-status", "host-stop", "device-status"):
            remote = commands.add_parser(action)
            remote.add_argument("--socket", type=Path, required=True)
        console = commands.add_parser("console", help="Operate resident programs and edit offline configuration drafts")
        console.add_argument("--file-root", type=Path, help="User workspace shown by Files; defaults to --home (~/Culsma)")
        console.add_argument("--socket", type=Path, required=True)
        console.add_argument("--port", type=int, default=8765)
        console.add_argument("--drafts-db", type=Path, default=Path("run-artifacts/console/drafts.sqlite3"))
        console.add_argument("--program-root", type=Path, help="Allow console selection of .culs files under this directory")
        console.add_argument("--home", type=Path, default=Path.home() / "Culsma", help="User Home directory; programs default to HOME/projects")
        console.add_argument("--program-store", type=Path, default=Path("run-artifacts/console/programs"))
        mcp = commands.add_parser('mcp', help='Expose the OS tools over MCP stdio or an authenticated tunnel')
        mcp.add_argument('--transport', choices=('stdio', 'http'), default='stdio')
        mcp.add_argument('--station-id', help='Required for HTTP transport')
        mcp.add_argument('--grants', type=Path, help='Automation grant directory for HTTP transport')
        mcp.add_argument('--port', type=int, default=8768, help='HTTP loopback port')
        mcp.add_argument("--file-root", type=Path, help="User workspace shown by Files; defaults to --home (~/Culsma)")
        mcp.add_argument('--socket',type=Path,required=True)
        mcp.add_argument('--host-db', type=Path, help='Use the local desktop system database')
        mcp.add_argument('--program-root',type=Path)
        mcp.add_argument('--drafts-db',type=Path,help='Configuration store shared with the native console')
        mcp.add_argument("--home", type=Path, default=Path.home() / "Culsma", help="User Home directory; programs default to HOME/projects")
        mcp.add_argument('--program-store',type=Path,default=Path('run-artifacts/console/programs'))
        remote_mcp = commands.add_parser('remote-mcp', help='Read one remote station over MCP stdio')
        remote_mcp.add_argument('--station-id', required=True)
        remote_mcp.add_argument('--connection', choices=list(RemoteConnectionMode),
                                help='Remote connection mode (inferred if omitted)')
        remote_mcp.add_argument('--url', required=True)
        remote_mcp.add_argument('--token-file', type=Path, required=True)
        remote_mcp.add_argument('--access-token-file', type=Path,
                                help='Private JSON file with Cloudflare Access client_id and client_secret')
        remote_serve = commands.add_parser('remote-serve', help='Serve remote reads on station loopback')
        remote_serve.add_argument('--station-id', required=True)
        remote_serve.add_argument('--socket', type=Path, required=True)
        remote_serve.add_argument('--grants', type=Path, required=True)
        remote_serve.add_argument('--port', type=int, default=8768)
        remote_grant = commands.add_parser('remote-grant', help='Issue an expiring station read credential')
        remote_grant.add_argument('--station-id', required=True)
        remote_grant.add_argument('--grants', type=Path, required=True)
        remote_grant.add_argument('--subject', required=True)
        remote_grant.add_argument('--scope', choices=('read', 'automation'), default='read')
        remote_grant.add_argument('--hours', type=int, default=24)
        remote_grant.add_argument('--token-file', type=Path, required=True)
        desktop = commands.add_parser("desktop", help="Start the local desktop console and resident as one product")
        desktop.add_argument("--file-root", type=Path, help="User workspace shown by Files; defaults to --home (~/Culsma)")
        desktop.add_argument("--state-dir", type=Path, default=Path("run-artifacts/desktop"))
        desktop.add_argument("--remote-access", action="store_true", help="Allow the native station console to manage remote MCP")
        endpoint = desktop.add_mutually_exclusive_group()
        endpoint.add_argument("--socket", type=Path, help="Attach to this existing resident instead of starting one")
        endpoint.add_argument("--resident-socket", type=Path, help="Private endpoint for a resident started by the desktop product")
        desktop.add_argument("--driver", default="opentrons-simulator")
        desktop.add_argument("--driver-config", type=Path)
        desktop.add_argument("--program-root", type=Path)
        desktop.add_argument("--home", type=Path, default=Path.home() / "Culsma", help="User Home directory; programs default to HOME/projects")
        desktop.add_argument("--drafts-db", type=Path)
        desktop.add_argument("--application", type=Path, help="Built Flutter executable; normally installed with the product")
        service = commands.add_parser('device-service',help='Describe, initialize, observe or cancel a driver-provided station service')
        service.add_argument('--socket',type=Path,required=True)
        service.add_argument('--action',choices=['describe','initialize','status','cancel'],default='describe')
        service.add_argument('--request-id')
        service.add_argument('--method-id')
        service.add_argument('--bundle-sha256')
        service.add_argument('--acknowledge-clearance',action='store_true')
        update = commands.add_parser('software-update', help='Stage/select/rollback Python components without reinstalling the App')
        update.add_argument('action', choices=('status', 'stage', 'select', 'rollback'))
        update.add_argument('--root', type=Path, required=True)
        update.add_argument('--manifest', type=Path)
        update.add_argument('--generation')
        update.add_argument('--expected-generation')
        args = parser.parse_args(argv)
        if args.command == 'software-update':
            from culsma_os.software_updates.repository import SoftwareUpdates
            updates = SoftwareUpdates(args.root)
            if args.action == 'status':
                result = updates.status()
            elif args.action == 'stage':
                if args.manifest is None:
                    parser.error('--manifest is required for staging')
                result = updates.stage(args.manifest, args.expected_generation)
            elif args.action == 'select':
                if args.generation is None:
                    parser.error('--generation is required for selection')
                result = updates.select(args.generation, args.expected_generation)
            else:
                result = updates.rollback(args.expected_generation)
            print(json.dumps(result, indent=2))
            return
        if args.command in {'remote-mcp', 'remote-serve', 'remote-grant'}:
            try:
                CulsmaOSCLI.remote_access(args)
            except (ValueError, OSError, ImportError) as error:
                parser.exit(2, f'{error}\n')
            return
        if args.command == 'device-service':
            from culsma_os.program_manager.adapters.resident import ResidentClientAdapter
            value={'action':args.action,'request_id':args.request_id,'method_id':args.method_id,
                'bundle_sha256':args.bundle_sha256,'acknowledge_clearance':args.acknowledge_clearance}
            try: result=ResidentClientAdapter(args.socket).execute({'action':'station-service','station_service_request':value})
            except (ValueError,OSError) as error: parser.exit(2,f'{error}\n')
            print(json.dumps(result,ensure_ascii=False,default=str))
            return
        if args.command == 'setup' and args.socket:
            from culsma_os.program_manager.adapters.resident import ResidentClientAdapter
            payload = {'action':'setup-'+args.action,'run_id':args.run_id,
                'setup_fingerprint':args.fingerprint,'setup_preferences':args.preferences,
                'setup_acknowledged':args.acknowledge,'request_id':args.request_id}
            try:
                result = ResidentClientAdapter(args.socket).execute(payload)
            except (ValueError, OSError) as error:
                parser.exit(2, f'{error}\n')
            print(json.dumps(result, default=str))
            raise SystemExit(0)
        if args.command == 'setup':
            from culsma_os.program_manager.models import RunSetupCommandRequest
            request = RunSetupCommandRequest(args.action, args.run_id,
                HostBuildContext(args.host_db, args.driver, args.driver_config, args.artifacts_dir / 'driver', args.station_id),
                args.fingerprint, args.preferences, args.acknowledge)
            try:
                result = OSApplicationFactory().build_setup_commands().execute(request)
            except (ValueError, OSError, KeyError) as error:
                parser.exit(2, f'{error}\n')
            print(json.dumps(result, default=str))
            raise SystemExit(0)
        if args.command == 'mcp':
            from culsma_os.console.models import ConsoleSettings
            from culsma_os.console.providers import ConsoleApplicationFactory
            settings = ConsoleSettings(args.socket, port=args.port, drafts_path=args.drafts_db,
                program_root=args.program_root, program_store=args.program_store,
                home_path=args.home, file_root=args.file_root, system_database=args.host_db)
            try:
                if args.transport == 'http':
                    from culsma_os.remote_access.adapters.console_http import RemoteConsoleHTTP

                    if not args.station_id or args.grants is None:
                        raise ValueError('HTTP MCP requires --station-id and --grants')
                    RemoteConsoleHTTP(settings, args.station_id, args.grants).serve(settings.port)
                else:
                    ConsoleApplicationFactory().build_mcp(settings).execute()
            except (ImportError,ValueError,OSError) as error:
                parser.exit(2,f'{error}\n')
            return
        if args.command == "desktop":
            import sys
            from culsma_os.console.models import ConsoleSettings
            from culsma_os.console.providers import ConsoleApplicationFactory
            state = args.state_dir.resolve()
            socket = (args.socket or args.resident_socket).resolve() if args.socket or args.resident_socket else state / 'station.sock'
            native = 'console/native/windows/culsma_console.exe' if sys.platform == 'win32' else 'console/native/culsma_console.app/Contents/MacOS/culsma_console'
            application = args.application or Path(__file__).parent / native
            if not application.is_file():
                parser.exit(2, "DESKTOP_APPLICATION_NOT_INSTALLED: build the bundled console or supply --application\n")
            if not args.socket and args.driver_config is None:
                parser.exit(2, "DESKTOP_DRIVER_CONFIGURATION_REQUIRED\n")
            resident_command = None if args.socket else [sys.executable, '-m', 'culsma_os.cli', 'serve',
                '--socket', str(socket), '--host-db', str(state / 'os.sqlite3'), '--driver', args.driver,
                '--driver-config', str(args.driver_config.resolve()), '--station-id', 'desktop',
                '--artifacts-dir', str(state / 'runs')]
            settings = ConsoleSettings(socket, 0, args.drafts_db.resolve() if args.drafts_db else state / 'drafts.sqlite3',
                args.program_root.resolve() if args.program_root else None, state / 'programs', args.home, file_root=args.file_root,
                system_database=state / 'os.sqlite3' if resident_command else None)
            try:
                application = ConsoleApplicationFactory().build_desktop(
                    settings, application.resolve(), resident_command, state / 'resident.log',
                    remote_grants=state / 'remote-pairings' if args.remote_access else None)
                result = application.execute()
            except (ValueError, OSError) as error:
                parser.exit(2, f"{error}\n")
            raise SystemExit(result)
        if args.command == "console":
            from culsma_os.console.models import ConsoleSettings
            from culsma_os.console.providers import ConsoleApplicationFactory
            try:
                server = ConsoleApplicationFactory().build(ConsoleSettings(args.socket.resolve(), args.port, args.drafts_db.resolve(), args.program_root, args.program_store.resolve(), args.home, file_root=args.file_root))
            except (ValueError, OSError) as error:
                parser.exit(2, f"{error}\n")
            try:
                print(f"Station console: {server.url}", flush=True)
                print("Draft editing is offline; explicit application is handled by the resident service.", flush=True)
                server.serve_forever(poll_interval=0.2)
            except KeyboardInterrupt:
                pass
            finally:
                server.server_close()
            raise SystemExit(0)
        if args.command == "serve":
            from culsma_os.lifecycle_manager.models import ResidentHostSettings
            import signal
            context = HostBuildContext(args.host_db.resolve(), args.driver,
                args.driver_config.resolve() if args.driver_config else None,
                args.artifacts_dir.resolve() / "driver", args.station_id,
                workspace_config_path=args.workspace_config.resolve() if args.workspace_config else None)
            host = OSApplicationFactory().build_resident_host(ResidentHostSettings(context, args.socket.resolve()))
            previous = signal.signal(signal.SIGTERM, host.request_stop)
            try:
                host.serve()
            except (DriverLoadError, ValueError, OSError) as error:
                parser.exit(2, f"{error}\n")
            finally:
                signal.signal(signal.SIGTERM, previous)
            raise SystemExit(0)
        if args.command in {"submit", "runs", "host-status", "host-stop", "device-status"} or getattr(args, "socket", None):
            from culsma_os.program_manager.adapters.resident import ResidentClientAdapter
            payload = {"action": "shutdown" if args.command == "host-stop" else args.command}
            if args.command == "submit":
                payload.update(source=str(args.source.resolve()),
                    material_state=str(args.material_state.resolve()) if args.material_state else None,
                    library_roots=[str(p.resolve()) for p in args.library_root])
                if args.request_id:
                    payload["request_id"] = args.request_id
            elif hasattr(args, "run_id"):
                payload["run_id"] = args.run_id
            try:
                result = ResidentClientAdapter(args.socket).execute(payload)
            except (ValueError, OSError) as error:
                parser.exit(2, f"{error}\n")
            print(json.dumps(result, ensure_ascii=False, default=str))
            raise SystemExit(0)

        if args.command in {"resume", "pause", "cancel", "status"}:
            if args.host_db is None:
                parser.error("provide --socket for a resident host or --host-db for an embedded run")
            request = RunControlRequest(args.command, args.run_id,
                HostBuildContext(args.host_db, args.driver, args.driver_config,
                                 args.artifacts_dir / "driver", args.station_id,
                                 workspace_config_path=args.workspace_config))
            try:
                applications = OSApplicationFactory()
                if args.command == "status" and args.report:
                    from contextlib import closing
                    context = applications.saved_run_context(request.context)
                    with closing(applications.build_run_inspector(context)) as inspector:
                        result = inspector.execute(request)
                else:
                    result = applications.build_run_controller().execute(request)
            except (DriverLoadError, ValueError, OSError, KeyError) as error:
                parser.exit(2, f"{error}\n")
            print(json.dumps(result, ensure_ascii=False, default=str))
            raise SystemExit(0 if args.command != "resume" or result["ok"] else 1)
        request = CommandRequest(
            input_paths=args.inputs,
            fail_ops=set(args.fail_op),
            material_state_path=args.material_state,
            inventory_path=args.inventory_check,
            library_roots=args.library_root,
            driver_name=args.driver,
            driver_config_path=args.driver_config,
            driver_artifacts_dir=args.artifacts_dir / "driver",
            execution_mode="os" if args.command == "run" else "driver",
            host_database_path=args.host_db or args.artifacts_dir / "culsma-os.sqlite3",
            station_id=args.station_id,
            workspace_config_path=args.workspace_config,
        )
        try:
            result = OSApplicationFactory().build_program_runner().execute(request)
        except (DriverLoadError, ValueError, OSError) as error:
            parser.exit(2, f"{error}\n")
        write_run_artifacts(result, args.artifacts_dir)
        print(
            format_batch_terminal_result(result)
            if result.get("batch")
            else format_terminal_result(result)
        )
        raise SystemExit(0 if result["output"]["ok"] else 1)


    @staticmethod
    def remote_access(args):
        from culsma_os.remote_access.providers import RemoteAccessFactory

        factory = RemoteAccessFactory()
        if args.command == 'remote-mcp':
            transport = factory.build_transport(args.url, args.token_file, mode=args.connection,
                                                access_token_file=args.access_token_file)
            factory.build_mcp(args.station_id, transport).serve()
        elif args.command == 'remote-serve':
            import logging

            logging.basicConfig(level=logging.INFO)
            with factory.build_read_server(args.station_id, args.grants, args.socket, args.port) as server:
                try:
                    server.serve_forever()
                except KeyboardInterrupt:
                    pass
        else:
            from culsma_os.remote_access.adapters.identity import FileRemoteIdentityAdapter
            from culsma_os.remote_access.models import RemoteAccessSettings

            settings = RemoteAccessSettings(args.station_id)
            grant = FileRemoteIdentityAdapter(args.grants, settings.station_id, scope=args.scope)
            print(grant.issue(args.subject, args.hours, args.token_file))


if __name__ == "__main__":
    CulsmaOSCLI.main()
