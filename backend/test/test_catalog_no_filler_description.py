"""Undocumented components must not get a template description."""

import pathlib

from src.analysis.code_analyzer import CodeAnalyzer
from src.catalog.component_catalog import ComponentCatalog, SimpleBusinessBehaviorAnalyzer
from src.core.models import BusinessBehavior, Component, ComponentAttributes, ComponentType
from src.mcp.tools import query_tools

SOURCE = "LIMIT = 3\n\n\ndef pay(x):\n    return x\n"


def _analyze(tmp_path: pathlib.Path, source: str = SOURCE):
    (tmp_path / "m.py").write_text(source)
    analyzer = CodeAnalyzer(ComponentCatalog(SimpleBusinessBehaviorAnalyzer()))
    kb = analyzer.analyze_directory(tmp_path, space_id="t")
    return {c.name.rsplit(".", 1)[-1]: c for c in kb.components}


def _component(name: str, ctype: ComponentType, documentation=None) -> Component:
    return Component(
        id=f"{name}_x",
        type=ctype,
        file_path=pathlib.Path("m.py"),
        line_number=1,
        end_line_number=2,
        language="python",
        attributes=ComponentAttributes(documentation=documentation),
    )


def test_undocumented_function_has_empty_description(tmp_path):
    comps = _analyze(tmp_path)
    assert comps["pay"].business_behavior.description == ""


def test_undocumented_constant_has_empty_description(tmp_path):
    comps = _analyze(tmp_path)
    assert comps["LIMIT"].business_behavior.description == ""


def test_reload_keeps_relevance_for_undocumented_component():
    analyzer = SimpleBusinessBehaviorAnalyzer()
    comp = _component("pay", ComponentType.FUNCTION)
    first = ComponentCatalog(analyzer)
    first.add_component(comp)
    comp.business_behavior.business_relevance_score = 0.9
    comp.business_behavior.business_relevance_tier = "high"

    # Adding a stored component to a fresh catalog (a space load) must not re-run
    # the analyzer over what has already been recorded.
    reloaded = ComponentCatalog(analyzer)
    reloaded.add_component(comp)

    kept = reloaded.get_all_components()[0].business_behavior
    assert kept.business_relevance_score == 0.9
    assert kept.business_relevance_tier == "high"


def test_documentation_is_still_the_description():
    comp = _component("pay", ComponentType.FUNCTION, documentation="Charge a card.")
    behavior = SimpleBusinessBehaviorAnalyzer().analyze_business_behavior(comp)
    assert behavior.description == "Charge a card."


def test_domain_concepts_still_detected_without_description():
    comp = _component("validate_password", ComponentType.FUNCTION)
    behavior = SimpleBusinessBehaviorAnalyzer().analyze_business_behavior(comp)
    assert behavior.description == ""
    assert "validation" in behavior.domain_concepts
    assert "authentication" in behavior.domain_concepts


def test_llm_description_is_not_overwritten_by_analyzer():
    comp = _component("pay", ComponentType.FUNCTION)
    comp.business_behavior = BusinessBehavior(description="Charges the customer's card.")
    catalog = ComponentCatalog(SimpleBusinessBehaviorAnalyzer())
    catalog.add_component(comp)
    assert catalog.get_all_components()[0].business_behavior.description == (
        "Charges the customer's card."
    )


def test_mcp_formatting_omits_purpose_when_description_empty(tmp_path):
    comp = _analyze(tmp_path)["pay"]
    text = query_tools._format_component(comp.to_dict())
    assert "Purpose:" not in text
