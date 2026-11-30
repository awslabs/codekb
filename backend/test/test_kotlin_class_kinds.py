"""Kotlin interfaces and enum classes get their own component types (part of #52)."""

from src.analysis.code_analyzer import CodeAnalyzer
from src.catalog.component_catalog import ComponentCatalog
from src.core.models import ComponentType

SOURCE = """package shop

interface Shape {
    fun area(): Double
}

enum class Color {
    RED,
    GREEN
}

abstract class Base : Shape {
    abstract fun name(): String
}

open class Circle(val r: Double) : Base() {
    override fun area(): Double {
        return 3.14 * r * r
    }

    override fun name(): String {
        return "circle"
    }
}

object Registry {
    fun all(): List<Shape> = listOf()
}
"""


def test_kotlin_interface_and_enum_class_types(tmp_path):
    (tmp_path / "Shapes.kt").write_text(SOURCE)
    kb = CodeAnalyzer(ComponentCatalog(None)).analyze_directory(tmp_path, "space")
    types = {c.get_simple_name(): c.type for c in kb.components}

    assert types["Shape"] == ComponentType.INTERFACE
    assert types["Color"] == ComponentType.ENUM
    assert types["Base"] == ComponentType.CLASS
    assert types["Circle"] == ComponentType.CLASS
    assert types["Registry"] == ComponentType.CLASS
    # Members keep their parent: the interface method is still a method of Shape.
    area = [c for c in kb.components if c.get_simple_name() == "area"]
    assert {c.parent_component.rsplit(".", 1)[-1] for c in area} == {"Shape", "Circle"}
