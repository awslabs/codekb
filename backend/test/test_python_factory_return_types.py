"""A Python method call on a value another call returned has a call-graph edge.

`make_repo().save()`, `repo = make_repo(); repo.save()` and
`repo = R(); repo.save()` (with `R` an import alias of `Repo`) all used to bind
only `make_repo` or nothing, even though the class is written down as the
factory's `-> Repo` annotation or as the imported name. `Repo.save` therefore
had no dependents and `trace_flow` stopped at the factory.

The type comes from the callable's own signature, keyed by component id rather
than by file processing order, so both file orders agree. Every negative case
below is a form where the class is NOT written down outright; each must add no
edge rather than guess one.
"""

import re
from pathlib import Path

import pytest

from src.analysis.code_analyzer import CodeAnalyzer
from src.catalog.component_catalog import ComponentCatalog
from src.core.models import Component
from src.flow.flow_analyzer import FlowAnalyzer

ISSUE_FIXTURE = {
    "shop/models.py": (
        "class Repo:\n"
        "    def save(self) -> str:\n"
        '        return "saved"\n'
        "\n"
        "\n"
        "class Audit:\n"
        "    def save(self) -> str:\n"
        '        return "audited"\n'
        "\n"
        "\n"
        "def make_repo() -> Repo:\n"
        "    return Repo()\n"
    ),
    "shop/service.py": (
        "from shop.models import Repo as R, make_repo\n"
        "\n"
        "\n"
        "def chained() -> str:\n"
        "    return make_repo().save()\n"
        "\n"
        "\n"
        "def assigned() -> str:\n"
        "    repo = make_repo()\n"
        "    return repo.save()\n"
        "\n"
        "\n"
        "def constructed() -> str:\n"
        "    repo = R()\n"
        "    return repo.save()\n"
    ),
}

NEGATIVE_FIXTURE = {
    "shop/models.py": (
        "class Repo:\n"
        "    def save(self) -> str:\n"
        '        return "saved"\n'
        "\n"
        "\n"
        "class Widget:\n"
        "    pass\n"
        "\n"
        "\n"
        "def make_unannotated():\n"
        "    return Repo()\n"
        "\n"
        "\n"
        "def make_external() -> Widget:\n"
        "    return Widget()\n"
        "\n"
        "\n"
        "def make_unindexed() -> Unknown:\n"
        "    return Unknown()\n"
    ),
    "shop/service.py": (
        "from datetime import date as Repo\n"
        "from typing import Optional\n"
        "\n"
        "from shop.models import make_external, make_unannotated, make_unindexed\n"
        "\n"
        "\n"
        "def assigned_unannotated() -> str:\n"
        "    repo = make_unannotated()\n"
        "    return repo.save()\n"
        "\n"
        "\n"
        "def chained_unannotated() -> str:\n"
        "    return make_unannotated().save()\n"
        "\n"
        "\n"
        "def assigned_unindexed() -> str:\n"
        "    repo = make_unindexed()\n"
        "    return repo.save()\n"
        "\n"
        "\n"
        "def chained_unindexed() -> str:\n"
        "    return make_unindexed().save()\n"
        "\n"
        "\n"
        "def assigned_external() -> str:\n"
        "    widget = make_external()\n"
        "    return widget.save()\n"
        "\n"
        "\n"
        "def aliased_library_class() -> str:\n"
        "    today = Repo()\n"
        "    return today.save()\n"
    ),
    "shop/models_optional.py": (
        "from typing import Optional\n"
        "\n"
        "\n"
        "class Repo:\n"
        "    def save(self) -> str:\n"
        '        return "saved"\n'
        "\n"
        "\n"
        "def make_maybe() -> Optional[Repo]:\n"
        "    return Repo()\n"
        "\n"
        "\n"
        "def make_union() -> 'Repo | None':\n"
        "    return Repo()\n"
    ),
    "shop/optional_service.py": (
        "from shop.models_optional import make_maybe, make_union\n"
        "\n"
        "\n"
        "def assigned_optional() -> str:\n"
        "    repo = make_maybe()\n"
        "    return repo.save()\n"
        "\n"
        "\n"
        "def chained_union() -> str:\n"
        "    return make_union().save()\n"
    ),
}

AMBIGUOUS_FIXTURE = {
    "shop/alpha.py": (
        "class Alpha:\n"
        "    def save(self) -> str:\n"
        '        return "a"\n'
        "\n"
        "\n"
        "def make() -> Alpha:\n"
        "    return Alpha()\n"
    ),
    "shop/beta.py": (
        "class Beta:\n"
        "    def save(self) -> str:\n"
        '        return "b"\n'
        "\n"
        "\n"
        "def make() -> Beta:\n"
        "    return Beta()\n"
    ),
    "shop/gamma.py": ('class make:\n    def save(self) -> str:\n        return "g"\n'),
    "shop/imported.py": (
        "from shop.alpha import make\n\n\ndef imported() -> str:\n    return make().save()\n"
    ),
    "shop/local.py": (
        "class Local:\n"
        "    def save(self) -> str:\n"
        '        return "l"\n'
        "\n"
        "\n"
        "def make() -> Local:\n"
        "    return Local()\n"
        "\n"
        "\n"
        "def own() -> str:\n"
        "    return make().save()\n"
    ),
}


def _analyzer(
    root: Path, files: dict[str, str], *, reverse: bool
) -> tuple[FlowAnalyzer, list[Component]]:
    for relative, body in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
    catalog = ComponentCatalog(None)
    knowledge_base = CodeAnalyzer(catalog).analyze_directory(root, "space")
    # Both file orders must agree: return types are read from the recorded
    # signature, not from whichever file happened to be parsed first.
    components = sorted(knowledge_base.components, key=lambda c: str(c.file_path), reverse=reverse)
    analyzer = FlowAnalyzer(catalog)
    analyzer.build_call_graph(components)
    return analyzer, components


def _short(component_id: str) -> str:
    """Drop the space prefix and the id hash, as the issue's repro script does."""
    return re.sub(r"(<[0-9a-f]{12}>|_[0-9a-f]{12})(?=\.|$)", "", component_id.split("::", 1)[1])


def _dependents(analyzer: FlowAnalyzer, components: list[Component], short_id: str) -> set[str]:
    """The components that call `short_id`, e.g. `models.Repo.save`."""
    target = next(component for component in components if _short(component.id) == short_id)
    return {_short(dependent) for dependent in analyzer.analyze_dependencies(target.id).dependents}


def _edges(analyzer: FlowAnalyzer) -> list[tuple[str, str]]:
    """Every (caller, callee) pair the analyzer recorded."""
    return [
        (caller, callee) for caller, calls in analyzer._call_graph.items() for callee, _ in calls
    ]


@pytest.mark.parametrize("reverse", [False, True])
def test_the_three_written_down_forms_reach_the_method(tmp_path, reverse):
    analyzer, components = _analyzer(tmp_path, ISSUE_FIXTURE, reverse=reverse)

    assert _dependents(analyzer, components, "models.Repo.save") == {
        "service.assigned",
        "service.chained",
        "service.constructed",
    }
    # The class name in a call is not a receiver type: the other `save` stays clean.
    assert _dependents(analyzer, components, "models.Audit.save") == set()
    # The factory edge the issue reported is kept, not replaced.
    assert _dependents(analyzer, components, "models.make_repo") == {
        "service.assigned",
        "service.chained",
    }


@pytest.mark.parametrize("reverse", [False, True])
def test_a_type_that_is_not_written_down_adds_no_edge(tmp_path, reverse):
    analyzer, components = _analyzer(tmp_path, NEGATIVE_FIXTURE, reverse=reverse)

    # Unannotated factory, unindexed return type, a type without that method, a
    # union and an alias of a library class: none of them names a `save`.
    assert _dependents(analyzer, components, "models.Repo.save") == set()
    assert [
        (caller, callee)
        for caller, callee in _edges(analyzer)
        if callee.rsplit(".", 1)[-1] == "save"
    ] == []
    # A union or Optional is not reduced to one class by a guess.
    assert _dependents(analyzer, components, "models_optional.Repo.save") == set()


@pytest.mark.parametrize("reverse", [False, True])
def test_an_ambiguous_factory_name_and_the_callers_own_module(tmp_path, reverse):
    analyzer, components = _analyzer(tmp_path, AMBIGUOUS_FIXTURE, reverse=reverse)

    # Three modules define `make`; a bare call cannot pick one, so the returned
    # type is unknown and no edge is invented for the explicit import either.
    assert _dependents(analyzer, components, "alpha.Alpha.save") == set()
    assert _dependents(analyzer, components, "beta.Beta.save") == set()
    # An ambiguous name denotes a function, not this same-named class.
    assert _dependents(analyzer, components, "gamma.make.save") == set()
    # The module that defines `make` itself resolves its own function.
    assert _dependents(analyzer, components, "local.Local.save") == {"local.own"}
