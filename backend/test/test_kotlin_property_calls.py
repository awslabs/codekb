"""Regression tests for Kotlin calls through a class property.

Spring code in Kotlin injects a dependency through the primary constructor:
`class OwnerController(private val owners: OwnerRepository)`. A call through
that property (`owners.findAll()`) previously had no call-graph edge, and the
parser indexed no component for it, while the Java field form of the same class
did. These tests pin both halves of the fix:

  1. A `val`/`var` primary-constructor parameter is indexed as a property of
     its class, like a class-body `property_declaration` (V2 only).
  2. A call through a constructor property OR a class-body property resolves
     to the method on the property's declared type, independent of the order
     the files are processed in.
  3. A bare constructor parameter (no `val`/`var`) is not a property.
  4. An ambiguous declared type stays unresolved rather than binding by build
     order, matching the Java field mechanism.
"""

import tempfile
from pathlib import Path

import pytest

from src.analysis.code_analyzer import CodeAnalyzer
from src.catalog.component_catalog import ComponentCatalog
from src.core.file_utils import FileScanner
from src.flow.flow_analyzer import FlowAnalyzer


_CONTROLLER = """
package shop

class OwnerController(private val owners: OwnerRepository) {
    private val pets: PetRepository = PetRepository()

    fun list() = owners.findAll()

    fun petList() = pets.findAll()

    fun thisList() = this.owners.findAll()
}
"""

_REPOSITORIES = """
package shop

class OwnerRepository {
    fun findAll(): List<String> = listOf("ann")
}

class PetRepository {
    fun findAll(): List<String> = listOf("rex")
}
"""

_JAVA_OWNERS = """
package shop;

import java.util.List;

class OwnerRepository {
    List<String> findAll() { return List.of("ann"); }
}

public class OwnerController {
    private final OwnerRepository owners;

    public OwnerController(OwnerRepository owners) { this.owners = owners; }

    public List<String> list() { return owners.findAll(); }
}
"""


def _analyze(files: dict[str, str], reverse: bool = False):
    """Write files into a temp dir, analyze it, return (components, call graph)."""
    root = Path(tempfile.mkdtemp())
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    file_list = sorted(FileScanner().scan_directory(root), reverse=reverse)
    catalog = ComponentCatalog()
    analyzer = CodeAnalyzer(catalog)
    kb = analyzer.analyze_directory(root, space_id="t", files=file_list)
    graph = FlowAnalyzer(catalog).build_call_graph(
        kb.components, tree_cache=analyzer.take_parsed_trees()
    )
    return list(kb.components), graph


def _after_file(component_id):
    """The id past the file's path hash: `t::Owners<ab12>.C.m` -> `.C.m`."""
    return component_id.split(">", 1)[1]


def _component(components, suffix):
    return next(c for c in components if _after_file(c.id) == suffix)


def _callees(graph, caller):
    return {_after_file(callee) for callee in graph.get(caller.id, ())}


def test_kotlin_constructor_property_is_indexed():
    """A `val` primary-constructor parameter is a property of its class."""
    components, _ = _analyze({"controller.kt": _CONTROLLER, "repositories.kt": _REPOSITORIES})
    controller = _component(components, ".OwnerController")
    owners = _component(components, ".OwnerController.owners")

    assert owners.type.value == "constant"  # `val` — immutable
    assert owners.parent_component == controller.id
    assert owners.line_number == 4  # the class header line
    # The class-body property is still indexed as before.
    assert _component(components, ".OwnerController.pets").parent_component == controller.id


@pytest.mark.parametrize("reverse", [False, True], ids=["sorted", "reversed"])
def test_kotlin_property_calls_resolve_in_both_file_orders(reverse):
    """Calls through a constructor property and a class-body property reach
    the method on the property's declared type, whichever file is indexed first."""
    components, graph = _analyze(
        {"controller.kt": _CONTROLLER, "repositories.kt": _REPOSITORIES},
        reverse=reverse,
    )
    assert _callees(graph, _component(components, ".OwnerController.list")) == {
        ".OwnerRepository.findAll"
    }
    assert _callees(graph, _component(components, ".OwnerController.petList")) == {
        ".PetRepository.findAll"
    }
    # KotlinParser.extract_call_name keeps the literal `this.` prefix.
    assert _callees(graph, _component(components, ".OwnerController.thisList")) == {
        ".OwnerRepository.findAll"
    }


def test_kotlin_initializer_only_property_resolves():
    """`val owners = OwnerRepository()` infers its type from the constructor call."""
    components, graph = _analyze(
        {
            "controller.kt": (
                "package shop\n\nclass OwnerController {\n"
                "    private val owners = OwnerRepository()\n\n"
                "    fun list() = owners.findAll()\n}\n"
            ),
            "repository.kt": (
                "package shop\n\nclass OwnerRepository {\n"
                '    fun findAll(): List<String> = listOf("ann")\n}\n'
            ),
        }
    )
    assert _callees(graph, _component(components, ".OwnerController.list")) == {
        ".OwnerRepository.findAll"
    }


def test_kotlin_plain_constructor_parameter_is_not_a_property():
    """Only `val`/`var` makes a constructor parameter a property."""
    components, _ = _analyze(
        {"greeter.kt": "package shop\n\nclass Greeter(name: String) {\n    fun greet() = name\n}\n"}
    )
    assert not any(_after_file(c.id) == ".Greeter.name" for c in components)


def test_kotlin_ambiguous_property_type_registers_no_edge():
    """A declared type in more than one file stays unresolved, as for Java fields."""
    duplicate = """
package shop

class OwnerRepository {
    fun findAll(): List<String> = listOf("ann")
}
"""
    components, graph = _analyze(
        {
            "controller.kt": _CONTROLLER,
            "repositories_a.kt": duplicate,
            "repositories_b.kt": duplicate,
        }
    )
    assert _callees(graph, _component(components, ".OwnerController.list")) == set()


@pytest.mark.parametrize("reverse", [False, True], ids=["sorted", "reversed"])
def test_java_field_call_still_resolves(reverse):
    """The Java field mechanism this mirrors keeps working."""
    components, graph = _analyze({"Owners.java": _JAVA_OWNERS}, reverse=reverse)
    assert _callees(graph, _component(components, ".OwnerController.list")) == {
        ".OwnerRepository.findAll"
    }
