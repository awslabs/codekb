"""The summarizer receives a component's doc comment beside its source.

A Javadoc or a docstring is not in the component's lines, so the source slice in
the call-graph JSON never holds it. The graph carries ``documentation`` next to
``source`` instead, and the packer emits it, capped like the other readers of
the field, into the prompt data block.
"""

import json
from pathlib import Path

from src.catalog.component_catalog import ComponentCatalog
from src.core.models import (
    Component,
    ComponentAttributes,
    ComponentType,
    Parameter,
)
from src.flow.flow_analyzer import FlowAnalyzer
from src.vector.summarization_packer import SummarizationPacker
from src.vector.topdown_summarizer import _DESCRIPTION_PROMPT

# The field name the packer must emit into the prompt data block, and the cap
# the business-context inventories already put on the same value (doc[:240]).
FIELD_DOCUMENTATION = "documentation"
DOCUMENTATION_CHAR_LIMIT = 240


def _function(component_id: str, *, documentation: str | None = None) -> Component:
    return Component(
        id=component_id,
        type=ComponentType.FUNCTION,
        file_path=Path("pkg/m.py"),
        line_number=1,
        end_line_number=2,
        language="python",
        attributes=ComponentAttributes(
            signature="def a()",
            parameters=[Parameter(name="order")],
            documentation=documentation,
        ),
    )


def test_call_graph_with_source_carries_documentation(tmp_path: Path) -> None:
    """The doc comment rides beside the source; the lines stay the body's."""
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "m.py").write_text('def a():\n    """Doc."""\n    return 1\n')

    catalog = ComponentCatalog()
    catalog.add_component(_function("pkg.m.a", documentation='"""Doc."""'))
    analyzer = FlowAnalyzer(catalog)
    analyzer._call_graph = {}

    graph = analyzer.build_call_graph_with_source("pkg.m.a", 1, source_root=tmp_path)

    assert graph["documentation"] == '"""Doc."""'
    assert graph["lines"] == "1-2"


def test_packer_emits_documentation_with_the_source_and_caps_it() -> None:
    documentation = "/** " + "x" * (DOCUMENTATION_CHAR_LIMIT * 2) + " */"
    graph = {
        "id": "shop::Orders.place",
        "type": "method",
        "source": "public int place() {}\n",
        "documentation": documentation,
        "calls": [],
    }
    packer = SummarizationPacker(
        fetch_graph=lambda _id, _depth: graph,
        description_cache={},
        max_depth=1,
        max_input_words=0,
    )

    call = packer.build_individual("shop::Orders.place")[0]
    function = json.loads(call.text)[0]["functions"][0]

    assert function["source"] == "public int place() {}\n"
    assert function[FIELD_DOCUMENTATION] == documentation[:DOCUMENTATION_CHAR_LIMIT]


def test_packer_omits_documentation_when_the_declaration_has_none() -> None:
    graph = {
        "id": "shop::Orders.place",
        "type": "method",
        "source": "public int place() {}\n",
        "documentation": None,
        "calls": [],
    }
    packer = SummarizationPacker(
        fetch_graph=lambda _id, _depth: graph,
        description_cache={},
        max_depth=1,
        max_input_words=0,
    )

    call = packer.build_individual("shop::Orders.place")[0]

    assert FIELD_DOCUMENTATION not in json.loads(call.text)[0]["functions"][0]


def test_description_prompt_explains_the_documentation_field() -> None:
    """The packer emits the field; the prompt must tell the model what it is."""
    assert f'"{FIELD_DOCUMENTATION}"' in _DESCRIPTION_PROMPT
