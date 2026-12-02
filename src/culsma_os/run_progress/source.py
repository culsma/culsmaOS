"""Freeze program statements and resolve device steps to their CULS source."""


class RunProgressSource:
    @staticmethod
    def capture_program_statements(frontend, plan):
        """Freeze source excerpts at compilation, never reread an edited live file."""
        from pathlib import Path
        paths = {p.name: p.source_path for p in frontend.prepared_program.protocols}
        paths.update({f'{p.module}.{p.name}': p.source_path
                      for p in frontend.prepared_program.protocols if p.module})
        if len(frontend.entry_sources) == 1:
            paths['entry'] = frontend.entry_sources[0]
        sources = {}
        result = {}
        for protocol, step in RunProgressSource.collect_program_steps(plan):
            reference = (step.gate or {}).get('ref_meta', {}).get('ref_protocol', protocol)
            path = paths.get(reference)
            span = step.span
            if not path or not span:
                continue
            if path not in sources:
                sources[path] = Path(path).read_text(encoding='utf-8')
            source = sources[path]
            if 0 <= span.start < span.end <= len(source):
                end = span.end + (source[span.end:span.end + 1] == ';')
                result[step.step_id] = {'statement': source[span.start:end].strip(),
                                       'line': span.line, 'file': Path(path).name}
        return result

    @staticmethod
    def collect_program_steps(plan):
        from culsma.pipeline.plan_nodes import PlanStepTree
        result = []
        for protocol in plan.plans:
            pending = list(PlanStepTree.walk(protocol.steps))
            while pending:
                step = pending.pop(0)
                result.append((protocol.protocol_name, step))
                pending.extend(PlanStepTree.walk(step.args.get('body_steps', [])))
        return result

    @staticmethod
    def resolve_source_step_id(identity, steps):
        import re
        candidate = identity.split('/')[0] if isinstance(identity, str) else None
        if candidate in steps:
            return candidate
        # Runtime repeat prefixes are generated as <parent>.i<N>.<template>.
        if candidate:
            for suffix in reversed(re.split(r'\.i\d+\.', candidate)[1:]):
                if suffix in steps:
                    return suffix
        return None

    @staticmethod
    def resolve_active_statements(progress, plan, statements=None):
        if progress is None:
            return None
        steps = {step.step_id: (protocol, step)
                 for protocol, step in RunProgressSource.collect_program_steps(plan)}
        identities = [s['step_id'] for s in progress.get('current_steps', [])]
        if not identities and progress.get('state') == 'dispatched':
            identities = [progress.get('step_id')]
        references = []
        for identity in identities:
            # OS-generated /motion and /round suffixes retain their CULS owner.
            candidate = RunProgressSource.resolve_source_step_id(identity, steps)
            if candidate not in steps:
                continue
            protocol, step = steps[candidate]
            references.append({'step_id': candidate, 'protocol': protocol, 'operation': step.op,
                               'line': step.span.line if step.span else None,
                               **(statements or {}).get(candidate, {})})
        return {**progress, 'program_steps': references}
