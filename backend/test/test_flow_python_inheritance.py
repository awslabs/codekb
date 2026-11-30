"""Python inheritance edges: a subclass is a dependent of its base.

`build_call_graph` nodes are functions and methods; a class inheriting a base is
not a call. These tests pin the separate inheritance relationship that
`analyze_dependencies` reports for classes, and that it leaves callable
dependency output alone.
"""

import json
import shutil
from pathlib import Path

import pytest

from src.analysis.code_analyzer import CodeAnalyzer
from src.analysis.orchestrator import AnalysisOrchestrator
from src.catalog.component_catalog import ComponentCatalog
from src.core.models import ComponentType, KnowledgeBase
from src.flow.flow_analyzer import FlowAnalyzer
from src.persistence.knowledge_base_manager import KnowledgeBaseManager


POOLS = """class Pool:
    def release(self, number: int) -> str:
        return f"released {number}"


class VlanPool(Pool):
    pass


class UnitPool(Pool):
    def release(self, number: int) -> str:
        return "unit " + super().release(number)
"""


def _analyze(root: Path, files: dict, *, reverse: bool) -> tuple[FlowAnalyzer, dict, dict]:
    """Analyze ``files`` under ``root`` and return (analyzer, id by label, component by id)."""
    for relative_path, source in files.items():
        path = root / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)

    catalog = ComponentCatalog(None)
    kb = CodeAnalyzer(catalog).analyze_directory(root, "space")
    components = sorted(
        kb.components,
        key=lambda comp: (str(comp.file_path), comp.line_number, comp.id),
        reverse=reverse,
    )
    analyzer = FlowAnalyzer(catalog)
    analyzer.build_call_graph(components)

    by_id = {comp.id: comp for comp in kb.components}

    def label(component_id: str) -> str:
        comp = by_id[component_id]
        name = comp.get_simple_name()
        parent = by_id.get(comp.parent_component) if comp.parent_component else None
        if parent is not None and comp.type in (ComponentType.CLASS, ComponentType.METHOD):
            name = f"{parent.get_simple_name()}.{name}"
        return f"{comp.file_path.relative_to(root)}::{name}"

    ids = {label(comp.id): comp.id for comp in kb.components}
    return analyzer, ids, by_id


def _deps(analyzer: FlowAnalyzer, ids: dict, by_id: dict, label: str) -> tuple[set, set]:
    """Return (direct dependencies, dependents) of a component, as simple names."""

    def name(component_id: str) -> str:
        comp = by_id[component_id]
        simple = comp.get_simple_name()
        parent = by_id.get(comp.parent_component) if comp.parent_component else None
        if parent is not None and comp.type in (ComponentType.CLASS, ComponentType.METHOD):
            simple = f"{parent.get_simple_name()}.{simple}"
        return simple

    analysis = analyzer.analyze_dependencies(ids[label])
    return {name(dep) for dep in analysis.direct_dependencies}, {
        name(dep) for dep in analysis.dependents
    }


@pytest.mark.parametrize("reverse", [False, True])
def test_subclass_is_a_dependent_of_its_base_in_either_file_order(tmp_path, reverse):
    analyzer, ids, by_id = _analyze(tmp_path, {"pools.py": POOLS}, reverse=reverse)

    assert _deps(analyzer, ids, by_id, "pools.py::Pool")[1] == {"VlanPool", "UnitPool"}
    assert _deps(analyzer, ids, by_id, "pools.py::VlanPool")[0] == {"Pool"}
    assert _deps(analyzer, ids, by_id, "pools.py::UnitPool")[0] == {"Pool"}

    # Inheritance stays out of the call graph: classes are not call-graph nodes,
    # so call depths, traces and the persisted 2-tuple pairs are unchanged.
    assert ids["pools.py::Pool"] not in analyzer._call_graph
    # A base method gains no dependents from a subclass merely inheriting it.
    assert _deps(analyzer, ids, by_id, "pools.py::Pool.release")[1] == set()


def test_multiple_bases_are_all_direct_dependencies(tmp_path):
    analyzer, ids, by_id = _analyze(
        tmp_path,
        {
            "streams.py": (
                "class Reader:\n"
                "    pass\n\n\n"
                "class Writer:\n"
                "    pass\n\n\n"
                "class Duplex(Reader, (Writer), object):\n"
                "    pass\n"
            )
        },
        reverse=False,
    )

    assert _deps(analyzer, ids, by_id, "streams.py::Duplex")[0] == {"Reader", "Writer"}
    assert "Duplex" in _deps(analyzer, ids, by_id, "streams.py::Reader")[1]
    assert "Duplex" in _deps(analyzer, ids, by_id, "streams.py::Writer")[1]


def test_cross_file_import_resolves_the_base(tmp_path):
    analyzer, ids, by_id = _analyze(
        tmp_path,
        {
            "shop/base.py": "class Pool:\n    pass\n",
            "shop/sub.py": "from .base import Pool as Root\n\n\nclass VlanPool(Root):\n    pass\n",
        },
        reverse=True,
    )

    assert _deps(analyzer, ids, by_id, "shop/sub.py::VlanPool")[0] == {"Pool"}
    assert _deps(analyzer, ids, by_id, "shop/base.py::Pool")[1] == {"VlanPool"}


def test_nested_class_base_resolves_within_the_file(tmp_path):
    analyzer, ids, by_id = _analyze(
        tmp_path,
        {
            "nested.py": (
                "class Outer:\n"
                "    class Base:\n"
                "        pass\n\n\n"
                "class Sub(Outer.Base):\n"
                "    pass\n"
            )
        },
        reverse=False,
    )

    assert _deps(analyzer, ids, by_id, "nested.py::Sub")[0] == {"Outer.Base"}
    assert _deps(analyzer, ids, by_id, "nested.py::Outer.Base")[1] == {"Sub"}


def test_base_in_the_enclosing_class_body_is_visible(tmp_path):
    # A class statement's base list is evaluated in the block that contains it,
    # so the sibling class body is the innermost scope that can bind the name.
    analyzer, ids, by_id = _analyze(
        tmp_path,
        {
            "enclosing.py": (
                "class Outer:\n"
                "    class Base:\n"
                "        pass\n\n"
                "    class Sub(Base):\n"
                "        pass\n"
            )
        },
        reverse=False,
    )

    assert _deps(analyzer, ids, by_id, "enclosing.py::Outer.Sub")[0] == {"Outer.Base"}


def test_class_body_name_is_not_visible_from_a_method(tmp_path):
    # Inside a method the enclosing class body is not in the lookup, so this
    # class statement cannot name Outer.Base; no edge may be invented for it.
    analyzer, ids, by_id = _analyze(
        tmp_path,
        {
            "method.py": (
                "class Outer:\n"
                "    class Base:\n"
                "        pass\n\n"
                "    def make(self):\n"
                "        class Sub(Base):\n"
                "            pass\n"
                "        return Sub\n"
            )
        },
        reverse=False,
    )

    assert _deps(analyzer, ids, by_id, "method.py::make.Sub")[0] == set()


def test_external_base_creates_no_edge(tmp_path):
    analyzer, ids, by_id = _analyze(
        tmp_path,
        {
            "external.py": (
                "from collections.abc import Mapping\n"
                "from typing import Generic, TypeVar\n\n"
                "T = TypeVar('T')\n\n\n"
                "class External(Generic[T], Mapping, object):\n"
                "    pass\n"
            )
        },
        reverse=False,
    )

    assert _deps(analyzer, ids, by_id, "external.py::External")[0] == set()
    assert _deps(analyzer, ids, by_id, "external.py::External")[1] == set()


def test_ambiguous_base_name_creates_no_edge(tmp_path):
    analyzer, ids, by_id = _analyze(
        tmp_path,
        {
            "pkg_a/util.py": "class Base:\n    pass\n",
            "pkg_b/util.py": "class Base:\n    pass\n",
            # The import names ``util``, and two analyzed modules answer to that
            # tail. Neither may be picked.
            "ambiguous.py": "from util import Base\n\n\nclass App(Base):\n    pass\n",
            # An explicit package path is unambiguous and still resolves.
            "explicit.py": "from pkg_a.util import Base\n\n\nclass App(Base):\n    pass\n",
        },
        reverse=False,
    )

    assert _deps(analyzer, ids, by_id, "ambiguous.py::App")[0] == set()
    assert _deps(analyzer, ids, by_id, "pkg_a/util.py::Base")[1] == {"App"}
    assert _deps(analyzer, ids, by_id, "pkg_b/util.py::Base")[1] == set()


def test_callable_dependency_output_is_unchanged_by_inheritance(tmp_path):
    analyzer, ids, by_id = _analyze(
        tmp_path,
        {
            "repo.py": (
                "class Repo:\n"
                "    def save(self):\n"
                "        return 1\n\n"
                "    def run(self):\n"
                "        return self.save()\n\n\n"
                "class CachedRepo(Repo):\n"
                "    pass\n"
            )
        },
        reverse=False,
    )

    assert _deps(analyzer, ids, by_id, "repo.py::Repo.save") == (set(), {"Repo.run"})
    assert _deps(analyzer, ids, by_id, "repo.py::Repo.run") == ({"Repo.save"}, set())
    # The subclass inherits the base, so it depends on Repo, not on its methods.
    assert _deps(analyzer, ids, by_id, "repo.py::CachedRepo") == ({"Repo"}, set())


def _pool_dependencies(context) -> tuple[set, set, set]:
    """Return (Pool dependents, VlanPool bases, UnitPool bases) from a loaded context."""
    name_by_id = {comp.id: comp.get_simple_name() for comp in context.knowledge_base.components}
    class_ids = {
        comp.get_simple_name(): comp.id
        for comp in context.knowledge_base.components
        if comp.type == ComponentType.CLASS
    }

    def names(component_ids):
        return {name_by_id[component_id] for component_id in component_ids}

    pool = context.flow_analyzer.analyze_dependencies(class_ids["Pool"])
    vlan = context.flow_analyzer.analyze_dependencies(class_ids["VlanPool"])
    unit = context.flow_analyzer.analyze_dependencies(class_ids["UnitPool"])
    return names(pool.dependents), names(vlan.direct_dependencies), names(unit.direct_dependencies)


def test_reloaded_space_restores_inheritance_edges(tmp_path):
    root = tmp_path / "shop"
    root.mkdir()
    (root / "pools.py").write_text(POOLS)

    analyzed = AnalysisOrchestrator(KnowledgeBaseManager()).analyze_space(root, "subclass-reload")
    assert analyzed.knowledge_base.inheritance_graph

    # The server stores the KB as JSON and reads it back through from_dict.
    stored = json.loads(json.dumps(analyzed.knowledge_base.to_dict()))
    assert stored["inheritance_graph"]

    # The reloaded space must not need the source tree: every edge is persisted.
    shutil.rmtree(root)
    reloaded = AnalysisOrchestrator(KnowledgeBaseManager())._initialize_context(
        KnowledgeBase.from_dict(stored)
    )

    assert _pool_dependencies(reloaded) == ({"UnitPool", "VlanPool"}, {"Pool"}, {"Pool"})


def test_knowledge_base_without_inheritance_graph_loads_as_before(tmp_path):
    root = tmp_path / "shop"
    root.mkdir()
    (root / "pools.py").write_text(POOLS)

    analyzed = AnalysisOrchestrator(KnowledgeBaseManager()).analyze_space(root, "subclass-legacy")
    stored = json.loads(json.dumps(analyzed.knowledge_base.to_dict()))
    # A space stored before the field existed has no such key at all.
    legacy = {key: value for key, value in stored.items() if key != "inheritance_graph"}

    reloaded = AnalysisOrchestrator(KnowledgeBaseManager())._initialize_context(
        KnowledgeBase.from_dict(legacy)
    )

    assert reloaded.knowledge_base.inheritance_graph == {}
    # No inheritance dependents, and no error, exactly as before the feature.
    assert _pool_dependencies(reloaded) == (set(), set(), set())
