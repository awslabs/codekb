"""build_call_graph_with_source reads each file once per call."""

import builtins
from pathlib import Path

from src.analysis.code_analyzer import CodeAnalyzer
from src.analysis.orchestrator import AnalysisOrchestrator
from src.catalog.component_catalog import ComponentCatalog
from src.flow import flow_analyzer as flow_module
from src.flow.flow_analyzer import FlowAnalyzer


def _analyzer(folder: Path) -> FlowAnalyzer:
    """The flow analyzer of a space context, built the way analyze_space builds it."""
    catalog = ComponentCatalog(None)
    analyzer = CodeAnalyzer(catalog)
    kb = analyzer.analyze_directory(folder, "space")
    flow = FlowAnalyzer(catalog)
    flow.build_call_graph(kb.components, tree_cache=analyzer.take_parsed_trees())
    kb.call_graph = flow._call_graph
    return AnalysisOrchestrator(None)._initialize_context(kb).flow_analyzer


def test_one_open_per_file_per_call(tmp_path, monkeypatch):
    (tmp_path / "a.py").write_text(
        "from b import far\n\ndef top():\n    return mid() + far()\n\ndef mid():\n    return low()\n\ndef low():\n    return 1\n"
    )
    (tmp_path / "b.py").write_text("def far():\n    return 2\n")
    flow = _analyzer(tmp_path)
    top = next(cid for cid in flow._call_graph if cid.endswith(".top"))
    opened = []

    def counting_open(path, *args, **kwargs):
        opened.append(Path(path).name)
        return builtins.open(path, *args, **kwargs)

    monkeypatch.setattr(flow_module, "open", counting_open, raising=False)
    graph = flow.build_call_graph_with_source(top, 10)

    def ids(node):
        return [node["id"]] + [i for child in node["calls"] for i in ids(child)]

    assert len(ids(graph)) == 4  # top, mid, low, far
    assert sorted(opened) == ["a.py", "b.py"]
    assert "return low()" in graph["calls"][0]["source"]
