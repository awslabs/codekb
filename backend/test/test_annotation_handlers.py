"""Tests for the annotation-handler relation (issue #44), with a stand-in adapter.

The relation links an annotated method to an in-repo handler a framework may
run for it. It is stored apart from the call graph
(``KnowledgeBase.annotation_handlers``), so the call graph, and everything
computed from it, stays what it is without the relation. Covers the core
contract, how the relation surfaces in the labeled tool outputs, persistence
(create, load, refresh, knowledge bases of earlier formats) and that the
summarizer's input does not change. The Spring adapter has its own tests.
"""

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from src.analysis.code_analyzer import CodeAnalyzer
from src.analysis.content_hash import backfill_component_hashes
from src.analysis.orchestrator import AnalysisOrchestrator
from src.analysis.refresh_orchestrator import RefreshOrchestrator
from src.catalog.component_catalog import ComponentCatalog
from src.core.models import (
    BusinessBehavior,
    CallType,
    ChangeType,
    Component,
    ComponentType,
    DependencyAnalysis,
    FileChange,
    FlowStep,
    KnowledgeBase,
    path_prefix,
)
from src.flow import annotation_handlers
from src.flow.flow_analyzer import FlowAnalyzer
from src.mcp.tools.flow_tools import _format_call_graph, _format_dependencies, _format_flow
from src.persistence.knowledge_base_manager import KnowledgeBaseManager
from src.vector.summarization_packer import SummarizationPacker

# ── fixture sources ──────────────────────────────────────────────────────

POLICY_CHECK = """package com.example.annot;

public @interface PolicyCheck {
    String value() default "";
}
"""

TRANSFER_SERVICE = """package com.example.pay;

import com.example.annot.PolicyCheck;

public class TransferService {
    @PolicyCheck("P-17")
    public String transfer(String req) {
        return post(req);
    }

    String post(String req) {
        return req;
    }
}
"""

LEDGER_SERVICE = """package com.example.pay;

import com.example.annot.PolicyCheck;

@PolicyCheck("P-9")
public class LedgerService {
    public String settle(String req) {
        return req;
    }
}
"""

POLICY_ASPECT = """package com.example.aspect;

public class PolicyAspect {
    public Object apply(Object pjp, Object policyCheck) {
        return pjp;
    }

    public void applyToType() {
    }
}
"""

BASE_FILES = {
    "annot/PolicyCheck.java": POLICY_CHECK,
    "pay/TransferService.java": TRANSFER_SERVICE,
    "pay/LedgerService.java": LEDGER_SERVICE,
    "aspect/PolicyAspect.java": POLICY_ASPECT,
}

# (annotated method, handler, line) by id suffix, as an adapter would return them.
TRANSFER_LINK = ("TransferService.transfer", "PolicyAspect.apply", 6)
SETTLE_LINK = ("LedgerService.settle", "PolicyAspect.applyToType", 5)
LINKS = [TRANSFER_LINK, SETTLE_LINK]


def _suffix_adapter(links):
    """A stand-in adapter: links components by id suffix."""

    def adapter(components, get_tree):
        def find(suffix):
            return next((c.id for c in components if c.id.endswith(suffix)), None)

        for method, handler, line in links:
            if find(method) and find(handler):
                yield find(method), find(handler), line

    return adapter


@pytest.fixture
def adapters(monkeypatch):
    """Register stand-in adapters: ``adapters(links)``; ``[]`` registers none."""
    registered = []
    monkeypatch.setattr(annotation_handlers, "_adapters", lambda: list(registered))

    def register(links=LINKS, language="java"):
        registered[:] = [annotation_handlers.Adapter(language, _suffix_adapter(links))]

    register()
    return register


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, body in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")


def _analyze(root: Path, files: dict[str, str]):
    """Write files, analyze, and build the call graph like the service does."""
    _write(root, files)
    kb = CodeAnalyzer(ComponentCatalog(None)).analyze_directory(root, "space")
    catalog = ComponentCatalog(None)
    components = sorted(kb.components, key=lambda c: str(c.file_path))
    for comp in components:
        catalog.add_component(comp)
    analyzer = FlowAnalyzer(catalog)
    analyzer.build_call_graph(components)
    return kb, analyzer


def _cid(kb: KnowledgeBase, suffix: str) -> str:
    matches = [c.id for c in kb.components if c.id.endswith(suffix)]
    assert len(matches) == 1, f"{suffix!r} matched {matches}"
    return matches[0]


def _plain(analyzer: FlowAnalyzer) -> FlowAnalyzer:
    """The same call graph without the relation."""
    other = FlowAnalyzer(analyzer._component_repository)
    other._call_graph = analyzer._call_graph
    other._reverse_call_graph = analyzer._reverse_call_graph
    other._call_graph_built = True
    return other


# ── the core contract ────────────────────────────────────────────────────


class TestCoreContract:
    def test_adapter_triples_are_deduplicated_sorted_and_contained(self, monkeypatch, caplog):
        def good(components, get_tree):
            return [("m", "h2", 9), ("m", "h1", 4), ("m", "h1", 3), ("m", "m", 1), ("a", "h1", 2)]

        def other(components, get_tree):
            return [("m", "h1", 7)]

        def broken(components, get_tree):
            raise RuntimeError("boom")

        adapters = [
            annotation_handlers.Adapter("java", good),
            annotation_handlers.Adapter("java", other),
            annotation_handlers.Adapter("python", broken),
        ]
        monkeypatch.setattr(annotation_handlers, "_adapters", lambda: adapters)
        comps = [MagicMock(language="java"), MagicMock(language="python")]
        links = annotation_handlers.resolve_annotation_handlers(comps, lambda c: None)
        # One link per (method, handler) at its first line; no self-links.
        assert links == {"a": [("h1", 2)], "m": [("h1", 3), ("h2", 9)]}
        assert "boom" in caplog.text

    def test_links_are_kept_only_between_callables(self, tmp_path, adapters):
        adapters([("TransferService.transfer", "TransferService.post", 5),
                  ("TransferService.transfer", ".LedgerService", 5)])  # fmt: skip
        kb, analyzer = _analyze(tmp_path, BASE_FILES)
        transfer = _cid(kb, "TransferService.transfer")
        assert analyzer.annotation_handlers == {transfer: [(_cid(kb, "TransferService.post"), 5)]}

    def test_the_call_graph_is_untouched_by_the_relation(self, tmp_path, adapters):
        kb, analyzer = _analyze(tmp_path / "with", BASE_FILES)
        transfer = _cid(kb, "TransferService.transfer")
        assert analyzer.annotation_handlers[transfer] == [(_cid(kb, "PolicyAspect.apply"), 6)]
        adapters([])
        kb2, without = _analyze(tmp_path / "without", BASE_FILES)
        assert without.annotation_handlers == {}

        def rooted(graph):
            prefix = str(tmp_path)
            return (
                json.dumps(graph, sort_keys=True)
                .replace(prefix + "/with", "")
                .replace(prefix + "/without", "")
            )

        assert rooted(analyzer._call_graph) == rooted(without._call_graph)
        assert rooted(analyzer._reverse_call_graph) == rooted(without._reverse_call_graph)
        assert all(len(e) == 2 for calls in analyzer._call_graph.values() for e in calls)


# ── how the relation surfaces ────────────────────────────────────────────

DUAL_ROLE_RUNNER = """package com.example.pay;

import com.example.aspect.PolicyAspect;

public class Runner {
    private TransferService svc;
    private PolicyAspect policyAspect;

    public String run(String req) {
        svc.transfer(req);
        return follow(req);
    }

    String follow(String req) {
        policyAspect.apply(null, null);
        return req;
    }
}
"""

# The handler's only direct caller sits below the depth cut, so the handler
# is rendered as an annotation handler (at depth 3).
DEEP_DIRECT_RUNNER = DUAL_ROLE_RUNNER.replace(
    "    String follow(String req) {\n        policyAspect.apply(null, null);\n",
    "    String follow(String req) {\n        return relay(req);\n    }\n\n"
    "    String relay(String req) {\n        policyAspect.apply(null, null);\n",
)

NOTES = """package com.example.pay;

public class Notes {
    public String note(String text) {
        return text;
    }
}
"""

# The handler and a later plain call share a callee (Notes.note).
SHARED_CALLEE_FILES = {
    **BASE_FILES,
    "pay/Notes.java": NOTES,
    "pay/Runner.java": """package com.example.pay;

public class Runner {
    private TransferService svc;
    private Notes notes;

    public String run(String req) {
        svc.transfer(req);
        return record(req);
    }

    String record(String req) {
        return notes.note(req);
    }
}
""",
    "aspect/PolicyAspect.java": POLICY_ASPECT.replace(
        "package com.example.aspect;\n",
        "package com.example.aspect;\n\nimport com.example.pay.Notes;\n",
    )
    .replace("    public Object apply", "    private Notes notes;\n\n    public Object apply")
    .replace("return pjp;", 'notes.note("policy");\n        return pjp;'),
}

DIRECT_FIRST_SERVICE = TRANSFER_SERVICE.replace(
    "import com.example.annot.PolicyCheck;",
    "import com.example.annot.PolicyCheck;\nimport com.example.aspect.PolicyAspect;",
).replace(
    "    String post(String req) {\n",
    "    private PolicyAspect policyAspect;\n\n    String post(String req) {\n"
    "        policyAspect.apply(null, null);\n",
)


def _find(node, target):
    if node["id"] == target:
        return node
    for child in node["calls"]:
        found = _find(child, target)
        if found is not None:
            return found
    return None


def _plain_part(node):
    """The tool's graph without what the relation adds: handler nodes and keys."""
    return {
        **{k: v for k, v in node.items() if k not in ("calls", "annotation_handlers")
           and not k.startswith("also_")},
        "calls": [_plain_part(c) for c in node["calls"] if "edge_kind" not in c],
    }  # fmt: skip


def _packed(graph):
    """The one packed summarization call for ``graph``."""
    packer = SummarizationPacker(
        fetch_graph=lambda cid, depth: graph if cid == graph["id"] else None,
        description_cache={},
        max_depth=5,
        max_input_words=0,
    )
    (call,) = packer.build_individual(graph["id"])
    return call


class TestToolVisibility:
    def test_show_dependencies_lists_advised_by_and_advises(self, tmp_path, adapters):
        kb, analyzer = _analyze(tmp_path, BASE_FILES)
        transfer, advice = _cid(kb, "TransferService.transfer"), _cid(kb, "PolicyAspect.apply")
        deps = analyzer.analyze_dependencies(transfer)
        assert deps.advised_by == [advice]
        assert deps.direct_dependencies == [_cid(kb, "TransferService.post")]
        reverse = analyzer.analyze_dependencies(advice)
        assert reverse.advises == [transfer]
        assert reverse.dependents == []
        text = _format_dependencies(deps.to_dict())
        assert "Advised by (implicit annotation handlers, not direct calls):" in text
        assert "Advises (methods this handler implicitly wraps):" in _format_dependencies(
            reverse.to_dict()
        )

    def test_trace_flow_marks_annotation_steps(self, tmp_path, adapters):
        kb, analyzer = _analyze(tmp_path, BASE_FILES)
        advice, post = _cid(kb, "PolicyAspect.apply"), _cid(kb, "TransferService.post")
        flow = analyzer.trace_execution_flow(_cid(kb, "TransferService.transfer"), 5)
        # Calls first, then the handlers, each at its line.
        assert [(s.component, s.call_type, s.line_number) for s in flow.flow_steps] == [
            (post, CallType.DIRECT, 8),
            (advice, CallType.ANNOTATION, 6),
        ]
        assert f"--(advised by, implicit)--> {advice}" in _format_flow(flow.to_dict())
        assert flow.to_dict()["flow_steps"][1]["call_type"] == "annotation"

    def test_call_graph_with_source_labels_the_handler(self, tmp_path, adapters):
        kb, analyzer = _analyze(tmp_path, BASE_FILES)
        transfer = _cid(kb, "TransferService.transfer")
        graph = analyzer.build_call_graph_with_source(transfer, 5, include_annotation_handlers=True)
        handler = next(n for n in graph["calls"] if n.get("edge_kind") == "annotation")
        assert handler["id"] == _cid(kb, "PolicyAspect.apply")
        assert graph["annotation_handlers"] == [handler["id"]]
        assert "also_called_directly" not in handler and "annotation_handlers" not in handler
        human: list[str] = []
        _format_call_graph(graph, human, raw=False, seen=set())
        assert any("Relation: advised by (implicit annotation handler" in ln for ln in human)
        raw: list[str] = []
        _format_call_graph(graph, raw, raw=True, seen=set())
        assert any("[advised by: implicit annotation handler" in ln for ln in raw)

    def test_handler_rendered_under_a_direct_call_gets_a_dual_role_note(self, tmp_path, adapters):
        files = {**BASE_FILES, "pay/TransferService.java": DIRECT_FIRST_SERVICE}
        kb, analyzer = _analyze(tmp_path, files)
        advice = _cid(kb, "PolicyAspect.apply")
        graph = analyzer.build_call_graph_with_source(
            _cid(kb, "TransferService.transfer"), 5, include_annotation_handlers=True
        )
        handler = _find(graph, advice)
        assert "edge_kind" not in handler and handler["also_annotation_handler"] is True
        assert "also_annotation_handler" not in graph  # the root is never marked
        assert graph["annotation_handlers"] == [advice]  # though rendered under post
        human: list[str] = []
        _format_call_graph(graph, human, raw=False, seen=set())
        advised = [ln for ln in human if "Advised by (implicit, shown elsewhere" in ln]
        assert len(advised) == 1 and advised[0].endswith(advice)
        raw: list[str] = []
        _format_call_graph(graph, raw, raw=True, seen=set())
        header = next(ln for ln in raw if ln.strip().startswith(advice))
        assert "[also an implicit annotation handler for annotated methods in this graph]" in header
        assert "not a direct call" not in header
        assert f"ADVISED BY (implicit, shown elsewhere in this graph): {advice}" in "\n".join(raw)

    def test_handler_rendered_as_a_handler_notes_direct_calls(self, tmp_path, adapters):
        kb, analyzer = _analyze(tmp_path, {**BASE_FILES, "pay/Runner.java": DEEP_DIRECT_RUNNER})
        advice = _cid(kb, "PolicyAspect.apply")
        graph = analyzer.build_call_graph_with_source(
            _cid(kb, "Runner.run"), 3, include_annotation_handlers=True
        )
        handler = _find(graph, advice)
        assert handler is _find(graph, _cid(kb, "TransferService.transfer"))["calls"][-1]
        assert handler["edge_kind"] == "annotation"
        assert handler["also_called_directly"] is True
        human: list[str] = []
        _format_call_graph(graph, human, raw=False, seen=set())
        assert "Note: also called directly elsewhere in this graph" in "\n".join(human)

    def test_a_direct_call_renders_the_handler_before_the_relation(self, tmp_path, adapters):
        kb, analyzer = _analyze(tmp_path, {**BASE_FILES, "pay/Runner.java": DUAL_ROLE_RUNNER})
        advice, transfer = _cid(kb, "PolicyAspect.apply"), _cid(kb, "TransferService.transfer")
        graph = analyzer.build_call_graph_with_source(
            _cid(kb, "Runner.run"), 5, include_annotation_handlers=True
        )
        # transfer's handler is met first, yet follow's direct call renders it.
        assert [c["id"] for c in _find(graph, _cid(kb, "Runner.follow"))["calls"]] == [advice]
        assert _find(graph, advice)["also_annotation_handler"] is True
        assert _find(graph, transfer)["annotation_handlers"] == [advice]
        assert all("edge_kind" not in c for c in _find(graph, transfer)["calls"])

    def test_the_relation_leaves_the_plain_part_of_the_graph_unchanged(self, tmp_path, adapters):
        kb, analyzer = _analyze(tmp_path, SHARED_CALLEE_FILES)
        run, note = _cid(kb, "Runner.run"), _cid(kb, "Notes.note")
        with_handlers = analyzer.build_call_graph_with_source(
            run, 5, include_annotation_handlers=True
        )
        # The handler also calls note, but the later plain call keeps it.
        assert [c["id"] for c in _find(with_handlers, _cid(kb, "Runner.record"))["calls"]] == [note]
        assert _find(with_handlers, _cid(kb, "PolicyAspect.apply"))["calls"] == []
        assert _plain_part(with_handlers) == analyzer.build_call_graph_with_source(run, 5)


def _synthetic(call_graph, links) -> FlowAnalyzer:
    """A flow analyzer over a hand-written call graph and relation."""
    analyzer = FlowAnalyzer(MagicMock())
    analyzer._call_graph = {caller: list(calls) for caller, calls in call_graph.items()}
    analyzer._call_graph_built = True
    analyzer.set_annotation_handlers(links)
    return analyzer


def _steps(flow):
    return [(s.caller, s.component, s.call_type.value) for s in flow.flow_steps]


def _appended(with_links: FlowAnalyzer, without: FlowAnalyzer, start: str, depth: int):
    """The trace with the relation is the trace without it plus appended steps: returns those."""
    flow, plain = (
        with_links.trace_execution_flow(start, depth),
        without.trace_execution_flow(start, depth),
    )
    n = len(plain.flow_steps)
    assert _steps(flow)[:n] == _steps(plain)
    assert [s.line_number for s in flow.flow_steps[:n]] == [s.line_number for s in plain.flow_steps]
    assert [s.sequence_number for s in flow.flow_steps] == list(range(1, len(flow.flow_steps) + 1))
    assert (flow.incomplete, flow.circular_calls, flow.total_depth) == (
        plain.incomplete,
        plain.circular_calls,
        plain.total_depth,
    )
    return _steps(flow)[n:]


class TestTraceFlowOrder:
    """Handler steps are appended after every call step: the call steps, their
    order, ``incomplete``, ``circular_calls`` and ``total_depth`` stay what
    they are without the relation."""

    def test_a_caller_of_an_advised_callee_keeps_its_call_steps(self):
        # P calls A (advised by H), then C; C also calls H directly.
        graph = {"P": [("A", 1), ("C", 2)], "A": [], "C": [("H", 3)], "H": [("X", 4)],
                 "X": [("Y", 5)], "Y": []}  # fmt: skip
        for depth in (2, 3, 4, 10):
            links = _synthetic(graph, {"A": [["H", 1]]})
            assert _appended(links, _synthetic(graph, {}), "P", depth) == [("A", "H", "annotation")]

    def test_a_depth_limit_cuts_no_call_step(self):
        # P -> A1 -> A (advised by H); P also calls H directly; H -> X -> Y.
        graph = {"P": [("A1", 1), ("H", 2)], "A1": [("A", 3)], "A": [], "H": [("X", 4)],
                 "X": [("Y", 5)], "Y": []}  # fmt: skip
        for depth in (3, 4):
            links = _synthetic(graph, {"A": [["H", 3]]})
            assert _appended(links, _synthetic(graph, {}), "P", depth) == [("A", "H", "annotation")]
        flow = _synthetic(graph, {"A": [["H", 3]]}).trace_execution_flow("P", 4)
        assert ("X", "Y", "direct") in _steps(flow) and flow.incomplete is False

    def test_a_handler_reached_only_through_the_relation_is_traced_after_the_calls(self):
        # T calls P and is advised by H, which nothing calls; H -> X -> Z.
        graph = {"T": [("P", 1)], "P": [], "H": [("X", 2)], "X": [("Z", 3)], "Z": []}
        links, plain = _synthetic(graph, {"T": [["H", 7]]}), _synthetic(graph, {})
        assert _appended(links, plain, "T", 10) == [
            ("T", "H", "annotation"), ("H", "X", "direct"), ("X", "Z", "direct"),
        ]  # fmt: skip
        # The handler is one level below T: the depth limit cuts it without
        # marking the trace incomplete (the call trace is complete).
        assert _appended(links, plain, "T", 2) == [("T", "H", "annotation"), ("H", "X", "direct")]

    def test_handler_steps_follow_the_order_the_advised_methods_were_traced(self):
        graph = {"P": [("A", 1), ("B", 2)], "A": [], "B": [], "H0": [], "H1": [], "H2": []}
        relation = {"P": [["H0", 1]], "A": [["H1", 2]], "B": [["H2", 3]]}
        assert _appended(_synthetic(graph, relation), _synthetic(graph, {}), "P", 5) == [
            ("P", "H0", "annotation"), ("A", "H1", "annotation"), ("B", "H2", "annotation"),
        ]  # fmt: skip

    def test_every_trace_of_the_fixtures_keeps_its_call_steps(self, tmp_path, adapters):
        files = {
            **SHARED_CALLEE_FILES,
            "pay/Runner2.java": DUAL_ROLE_RUNNER.replace("Runner", "Runner2"),
        }
        kb, analyzer = _analyze(tmp_path, files)
        appended = 0
        for comp in kb.components:
            if comp.id in analyzer._call_graph:
                for depth in (1, 2, 3, 10):
                    appended += len(_appended(analyzer, _plain(analyzer), comp.id, depth))
        assert appended  # the relation shows up, only after the call steps


class TestUnlabeledDependencyOutputs:
    """Outputs that read the call graph alone do not see the relation."""

    def test_dependency_depth_and_paths_ignore_the_relation(self, tmp_path, adapters):
        kb, analyzer = _analyze(tmp_path, BASE_FILES)
        settle = analyzer.analyze_dependencies(_cid(kb, "LedgerService.settle"))
        assert settle.advised_by == [_cid(kb, "PolicyAspect.applyToType")]
        assert settle.dependency_depth == 0 and settle.direct_dependencies == []
        transfer, post = _cid(kb, "TransferService.transfer"), _cid(kb, "TransferService.post")
        assert analyzer.analyze_dependencies(transfer).dependency_depth == 1
        assert analyzer.find_dependency_path(transfer, _cid(kb, "PolicyAspect.apply")) is None
        assert analyzer.find_dependency_path(transfer, post) == [transfer, post]

    def test_a_handler_also_called_is_both_a_dependency_and_a_handler(self, tmp_path, adapters):
        files = {**BASE_FILES, "pay/TransferService.java": DIRECT_FIRST_SERVICE}
        kb, analyzer = _analyze(tmp_path, files)
        advice = _cid(kb, "PolicyAspect.apply")
        deps = analyzer.analyze_dependencies(_cid(kb, "TransferService.transfer"))
        assert advice in deps.transitive_dependencies
        assert advice not in deps.direct_dependencies
        assert deps.advised_by == [advice]

    def test_cycles_closed_only_by_the_relation_are_not_reported(self, tmp_path, adapters):
        aspect = (
            POLICY_ASPECT.replace(
                "package com.example.aspect;\n",
                "package com.example.aspect;\n\nimport com.example.pay.TransferService;\n",
            )
            .replace("    public Object apply", "    private TransferService transferService;\n\n"
                     "    public Object apply")
            .replace("return pjp;", 'transferService.transfer("retry");\n        return pjp;')
        )  # fmt: skip
        kb, analyzer = _analyze(tmp_path, {**BASE_FILES, "aspect/PolicyAspect.java": aspect})
        transfer, advice = _cid(kb, "TransferService.transfer"), _cid(kb, "PolicyAspect.apply")
        flow = analyzer.trace_execution_flow(transfer, 10)
        assert (advice, CallType.ANNOTATION) in [
            (s.component, s.call_type) for s in flow.flow_steps
        ]
        assert flow.circular_calls == []
        assert analyzer.analyze_dependencies(transfer).circular_dependencies == []

    def test_plain_call_cycles_are_still_reported(self, tmp_path, adapters):
        service = TRANSFER_SERVICE.replace(
            "        return req;\n    }\n}", "        return transfer(req);\n    }\n}"
        )
        kb, analyzer = _analyze(tmp_path, {**BASE_FILES, "pay/TransferService.java": service})
        transfer = _cid(kb, "TransferService.transfer")
        assert transfer in analyzer.trace_execution_flow(transfer, 10).circular_calls


class TestSummarizationIsUnchanged:
    """The relation is tool information only: the summarizer's input and call
    depths are what they are without it."""

    FILES = {**BASE_FILES, "pay/Runner.java": DUAL_ROLE_RUNNER}

    def test_the_summarizer_input_ignores_the_relation(self, tmp_path, adapters):
        kb, analyzer = _analyze(tmp_path, self.FILES)
        plain = _plain(analyzer)
        assert analyzer.annotation_handlers and not plain.annotation_handlers
        for comp in kb.components:
            if comp.type not in (ComponentType.METHOD, ComponentType.FUNCTION):
                continue
            graph = analyzer.build_call_graph_with_source(comp.id, 5)
            assert graph == plain.build_call_graph_with_source(comp.id, 5)
            call, plain_call = (
                _packed(graph),
                _packed(plain.build_call_graph_with_source(comp.id, 5)),
            )
            assert call.text == plain_call.text and call.source_ids == plain_call.source_ids
        tool_view = analyzer.build_call_graph_with_source(
            _cid(kb, "TransferService.transfer"), 5, include_annotation_handlers=True
        )
        assert any(c.get("edge_kind") == "annotation" for c in tool_view["calls"])

    def test_call_depths_ignore_the_relation(self, tmp_path, adapters):
        kb, analyzer = _analyze(tmp_path, self.FILES)
        plain = _plain(analyzer)
        assert analyzer.get_call_depths() == plain.get_call_depths()
        assert analyzer.get_max_depth() == plain.get_max_depth()
        settle, advice = _cid(kb, "LedgerService.settle"), _cid(kb, "PolicyAspect.applyToType")
        assert analyzer.get_call_depths()[settle] == analyzer.get_call_depths()[advice] == 0

    def test_the_service_gives_the_summarizer_calls_and_the_tool_handlers(self):
        from src.service.codekb_service import CodeKBService

        service = object.__new__(CodeKBService)  # the singleton guard is not under test
        ctx = MagicMock()
        ctx.catalog.find_component.return_value = MagicMock(type=ComponentType.METHOD)
        service._load_context = MagicMock(return_value=ctx)
        service.source_provider = MagicMock()
        service.source_provider.source_root.return_value.is_dir.return_value = True
        service.get_call_graph_with_source_diagnosed("space", "space::m", 3)
        assert ctx.flow_analyzer.build_call_graph_with_source.call_args.kwargs == {
            "include_annotation_handlers": False
        }
        service.get_call_graph_with_source("space", "space::m", 3)
        assert ctx.flow_analyzer.build_call_graph_with_source.call_args.kwargs == {
            "include_annotation_handlers": True
        }


# ── persistence ──────────────────────────────────────────────────────────


def _v2(file: str, chain: str) -> str:
    """An id minted the way main mints V2 ids (``stem<digest>.chain``)."""
    return f"space::{path_prefix(Path(file), None)}.{chain}"


S_A, S_B, H_H = _v2("S.java", "S.a"), _v2("S.java", "S.b"), _v2("H.java", "H.h")
T_TRANSFER, A_APPLY = _v2("T.java", "T.transfer"), _v2("A.java", "A.apply")


def _comp(cid: str, file: str, *, content_hash: str, desc: str = "") -> Component:
    return Component(
        id=cid,
        type=ComponentType.METHOD,
        file_path=Path(file),
        line_number=1,
        end_line_number=5,
        language="java",
        space_id="space",
        business_behavior=BusinessBehavior(description=desc),
        content_hash=content_hash,
    )


def _kb_dict(call_graph, **extra):
    return {
        "source_directory": "/repo",
        "components": [
            _comp(cid, file, content_hash=cid).to_dict()
            for cid, file in ((S_A, "S.java"), (S_B, "S.java"), (H_H, "H.java"))
        ],
        "call_graph": call_graph,
        "space_id": "space",
        **extra,
    }


def _context(kb: KnowledgeBase):
    return AnalysisOrchestrator(MagicMock())._initialize_context(kb)


class TestPersistence:
    def test_a_space_without_links_serializes_as_before(self):
        kb = KnowledgeBase.from_dict(_kb_dict({S_A: [[S_B, 4]]}))
        assert kb.annotation_handlers == {}
        assert set(kb.to_dict()) == {
            "source_directory", "components", "call_graph", "analysis_metadata", "created_at",
            "version", "space_id", "id_scheme",
        }  # fmt: skip
        deps = _context(kb).flow_analyzer.analyze_dependencies(S_A)
        assert deps.direct_dependencies == [S_B]
        assert "advised_by" not in deps.to_dict() and "advises" not in deps.to_dict()

    def test_the_relation_round_trips_and_loads_into_the_flow_analyzer(self):
        kb = KnowledgeBase.from_dict(_kb_dict({S_A: [[S_B, 4]], S_B: [], H_H: []}))
        kb.annotation_handlers = {S_A: [(H_H, 2)]}
        stored = json.loads(json.dumps(kb.to_dict()))
        assert stored["annotation_handlers"] == {S_A: [[H_H, 2]]}
        assert stored["call_graph"] == {S_A: [[S_B, 4]], S_B: [], H_H: []}
        flow = _context(KnowledgeBase.from_dict(stored)).flow_analyzer
        assert flow.annotation_handlers == {S_A: [(H_H, 2)]}
        assert flow.analyze_dependencies(S_A).advised_by == [H_H]
        assert flow.analyze_dependencies(H_H).advises == [S_A]
        assert flow.analyze_dependencies(H_H).dependents == []
        flow.set_annotation_handlers({S_A: [[H_H, 2, "a later field"]]})  # read as (handler, line)
        assert flow.annotation_handlers == {S_A: [(H_H, 2)]}

    def test_links_inside_the_call_graph_of_an_earlier_format_move_to_the_relation(self):
        """Earlier revisions of this work stored ``[handler, line, "annotation"]``
        entries inside the call graph: they load as the relation."""
        data = _kb_dict({S_A: [[S_B, 4], [H_H, 2, "annotation"]], S_B: [], H_H: [[S_B, 9]]})
        original = json.loads(json.dumps(data))
        kb = KnowledgeBase.from_dict(data)
        assert data == original  # the input is not modified
        assert kb.call_graph == {S_A: [[S_B, 4]], S_B: [], H_H: [[S_B, 9]]}
        assert kb.annotation_handlers == {S_A: [[H_H, 2]]}
        stored = kb.to_dict()
        assert stored["call_graph"] == kb.call_graph and stored["annotation_handlers"]
        ctx = _context(kb)
        deps = ctx.flow_analyzer.analyze_dependencies(S_A)
        assert deps.direct_dependencies == [S_B] and deps.advised_by == [H_H]
        assert ctx.statistics["call_graph_entries"] == 2

    def test_new_fields_default_when_absent(self):
        deps = DependencyAnalysis.from_dict({"component": S_A, "direct_dependencies": []})
        assert deps.advised_by == [] and deps.advises == []
        step = FlowStep(sequence_number=1, component=H_H, caller=S_A,
                        call_type=CallType.ANNOTATION, file_location=f"{S_A}:7", line_number=7)  # fmt: skip
        assert FlowStep.from_dict(step.to_dict()).call_type == CallType.ANNOTATION

    def test_analyze_space_persists_the_relation(self, tmp_path, adapters):
        _write(tmp_path / "repo", BASE_FILES)
        ctx = AnalysisOrchestrator(KnowledgeBaseManager()).analyze_space(
            tmp_path / "repo", "annotation-handlers-space"
        )
        transfer = _cid(ctx.knowledge_base, "TransferService.transfer")
        advice = _cid(ctx.knowledge_base, "PolicyAspect.apply")
        assert ctx.flow_analyzer.analyze_dependencies(transfer).advised_by == [advice]
        reloaded = KnowledgeBaseManager().import_knowledge_base("annotation-handlers-space")
        assert reloaded.annotation_handlers[transfer] == [[advice, 6]]
        assert all(len(e) == 2 for calls in reloaded.call_graph.values() for e in calls)


# ── refresh ──────────────────────────────────────────────────────────────


def _refresh_orchestrator(prior_kb: KnowledgeBase) -> RefreshOrchestrator:
    orch = RefreshOrchestrator(
        space_id="space",
        prior_status={"git_commit_hash": "old"},
        kb_manager=MagicMock(),
        vectors_client=MagicMock(),
        codekb_service=MagicMock(),
        git_ops=MagicMock(),
    )
    orch.kb_manager.import_knowledge_base.return_value = prior_kb
    return orch


def _indexed(root: Path) -> KnowledgeBase:
    """A knowledge base as stored after indexing ``root``."""
    kb = CodeAnalyzer(ComponentCatalog(None)).analyze_directory(root, "space")
    backfill_component_hashes(root, kb.components)
    catalog = ComponentCatalog(None)
    for comp in kb.components:
        catalog.add_component(comp)
    flow = FlowAnalyzer(catalog)
    flow.build_call_graph(kb.components)
    kb.call_graph = flow._call_graph
    kb.annotation_handlers = flow.annotation_handlers
    for comp in kb.components:  # persisted KBs hold repo-relative paths
        comp.file_path = Path(comp.file_path).resolve().relative_to(root.resolve())
    return kb


class TestRefresh:
    def test_changing_only_the_handler_does_not_mark_the_annotated_method_stale(self):
        prior_kb = KnowledgeBase(
            source_directory=Path("/repo"),
            space_id="space",
            components=[
                _comp(T_TRANSFER, "T.java", content_hash="ht", desc="moves money"),
                _comp(A_APPLY, "A.java", content_hash="ha", desc="checks policy"),
            ],
            call_graph={T_TRANSFER: [], A_APPLY: []},
            annotation_handlers={T_TRANSFER: [[A_APPLY, 7]]},
        )
        orch = _refresh_orchestrator(prior_kb)
        orch._file_changes = [FileChange("A.java", ChangeType.MODIFIED)]
        orch._parsed_components = [_comp(A_APPLY, "A.java", content_hash="ha2")]
        orch._step_merge()
        assert T_TRANSFER not in orch._refresh_plan.stale_caller_ids

    def test_refresh_recomputes_the_relation_and_changes_no_summary(self, tmp_path, adapters):
        """A main-written knowledge base (no relation) gains it on refresh."""
        old_root, clone = tmp_path / "old", tmp_path / "clone"
        changed = TRANSFER_SERVICE.replace("return req;", "return req.trim();")
        _write(old_root, BASE_FILES)
        _write(clone, {**BASE_FILES, "pay/TransferService.java": changed})
        adapters([])
        prior_kb = _indexed(old_root)
        assert prior_kb.annotation_handlers == {}
        prior_graph = json.loads(json.dumps(prior_kb.call_graph))

        def plan(links):
            adapters(links)
            kb = KnowledgeBase.from_dict(json.loads(json.dumps(prior_kb.to_dict())))
            orch = _refresh_orchestrator(kb)
            orch._clone_dir = clone
            orch._new_commit_hash = "new"
            orch._file_changes = [FileChange("pay/TransferService.java", ChangeType.MODIFIED)]
            orch._step_parse_changed()
            orch._step_merge()
            orch._step_rebuild_call_graph()
            return kb, orch._refresh_plan.components_to_summarize()

        kb, with_links = plan(LINKS)
        _, without_links = plan([])
        transfer, settle = _cid(kb, "TransferService.transfer"), _cid(kb, "LedgerService.settle")
        assert kb.annotation_handlers == {
            transfer: [(_cid(kb, "PolicyAspect.apply"), 6)],
            settle: [(_cid(kb, "PolicyAspect.applyToType"), 5)],
        }
        assert json.loads(json.dumps(kb.call_graph)) == prior_graph
        assert with_links == without_links
        assert _cid(kb, "TransferService.post") in with_links and settle not in with_links
