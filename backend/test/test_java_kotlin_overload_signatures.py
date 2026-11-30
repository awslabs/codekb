"""Regression tests for Java and Kotlin overload signatures.

tree-sitter puts annotations in a declaration's ``modifiers``, so the first
line of a Java or Kotlin declaration is often only its annotation. The old
signature was that first line, so two annotated overloads hashed the same text
and ``_disambiguate_overloads`` separated them with a counter in declaration
order: inserting an overload above them moved every id to another method.

Under ``IdScheme.V2_PATH`` the signature is built from the declaration head
without annotations, so each overload hashes its own parameter list and keeps
its id. ``IdScheme.V1_STEM`` keeps the first-line signature, because changing
it would move ids in legacy spaces.
"""

import tempfile
from pathlib import Path

from src.analysis.code_analyzer import CodeAnalyzer
from src.catalog.component_catalog import ComponentCatalog
from src.core.models import IdScheme

JAVA_V1 = """package shop;

@Service
public class Orders {
    @Transactional
    public void place(String sku) {}

    @Transactional
    public void place(String sku, int quantity) {}

    @Override
    public String toString() { return "orders"; }
}
"""

# v1 plus one more overload at the top of the class.
JAVA_V2 = """package shop;

@Service
public class Orders {
    @Transactional
    public void place(String sku, int quantity, boolean gift) {}

    @Transactional
    public void place(String sku) {}

    @Transactional
    public void place(String sku, int quantity) {}

    @Override
    public String toString() { return "orders"; }
}
"""

KOTLIN_V1 = """package shop

@Service
class Carts {
    @Transactional
    fun add(sku: String) {}

    @Transactional
    fun add(sku: String, quantity: Int) {}
}
"""

KOTLIN_V2 = """package shop

@Service
class Carts {
    @Transactional
    fun add(sku: String, quantity: Int, gift: Boolean) {}

    @Transactional
    fun add(sku: String) {}

    @Transactional
    fun add(sku: String, quantity: Int) {}
}
"""


def _analyze(files: dict[str, str], scheme: IdScheme = IdScheme.V2_PATH):
    """Write files into a temp dir, analyze it, return the catalog's components."""
    directory = Path(tempfile.mkdtemp())
    for name, content in files.items():
        (directory / name).write_text(content)
    catalog = ComponentCatalog()
    CodeAnalyzer(catalog).analyze_directory(directory, "t", id_scheme=scheme)
    return list(catalog._components.values())


def _callables(components, language, name):
    """Return the methods/functions of one name, in declaration order."""
    return [
        c
        for c in components
        if c.language == language
        and c.type.value in ("method", "function", "constructor")
        and c.get_simple_name() == name
    ]


def _by_parameters(components, language, name):
    """Map a callable's parameter names -> its component, for one name."""
    return {
        tuple(p.name for p in c.attributes.parameters): c
        for c in _callables(components, language, name)
    }


def test_java_overload_ids_survive_an_inserted_overload():
    """`place(sku)` and `place(sku, quantity)` keep their id when another
    overload is inserted above them: the id is the hash of their own
    parameter-bearing signature, not their declaration position."""
    old = _by_parameters(_analyze({"Orders.java": JAVA_V1}), "java", "place")
    new = _by_parameters(_analyze({"Orders.java": JAVA_V2}), "java", "place")

    assert set(old) == {("sku",), ("sku", "quantity")}
    assert set(new) == {("sku",), ("sku", "quantity"), ("sku", "quantity", "gift")}
    for parameters in (("sku",), ("sku", "quantity")):
        assert old[parameters].id == new[parameters].id


def test_kotlin_overload_ids_survive_an_inserted_overload():
    old = _by_parameters(_analyze({"Carts.kt": KOTLIN_V1}), "kotlin", "add")
    new = _by_parameters(_analyze({"Carts.kt": KOTLIN_V2}), "kotlin", "add")

    assert set(old) == {("sku",), ("sku", "quantity")}
    assert set(new) == {("sku",), ("sku", "quantity"), ("sku", "quantity", "gift")}
    for parameters in (("sku",), ("sku", "quantity")):
        assert old[parameters].id == new[parameters].id


def test_java_signatures_drop_declaration_annotations():
    components = _analyze({"Orders.java": JAVA_V1})
    places = _callables(components, "java", "place")
    orders = next(c for c in components if c.language == "java" and c.get_simple_name() == "Orders")

    assert {c.attributes.signature for c in places} == {
        "public void place(String sku)",
        "public void place(String sku, int quantity)",
    }
    assert orders.attributes.signature == "public class Orders"


def test_kotlin_signatures_drop_declaration_annotations():
    components = _analyze({"Carts.kt": KOTLIN_V1})
    adds = _callables(components, "kotlin", "add")
    carts = next(c for c in components if c.language == "kotlin" and c.get_simple_name() == "Carts")

    assert {c.attributes.signature for c in adds} == {
        "fun add(sku: String)",
        "fun add(sku: String, quantity: Int)",
    }
    assert carts.attributes.signature == "class Carts"


def test_multiline_parameter_lists_form_one_signature():
    """Whitespace is normalized before the 200-character cut, so a parameter
    list written over several lines is one signature line, and the overloads
    that used to share their first line now hash differently."""
    components = _analyze(
        {
            "Shop.java": """class Shop {
    @Transactional
    public void place(
        String sku,
        int quantity
    ) {}
    @Transactional
    public void place(
        String sku
    ) {}
}
""",
            "Shop.kt": """class Shop {
    @Transactional
    fun add(
        sku: String,
        quantity: Int
    ) {}

    @Transactional
    fun add(
        sku: String
    ) {}
}
""",
        }
    )

    java = {c.attributes.signature for c in _callables(components, "java", "place")}
    assert java == {
        "public void place(String sku, int quantity)",
        "public void place(String sku)",
    }
    kotlin = {c.attributes.signature for c in _callables(components, "kotlin", "add")}
    assert kotlin == {
        "fun add(sku: String, quantity: Int)",
        "fun add(sku: String)",
    }


def test_signature_is_cut_to_200_characters_after_normalization():
    """A signature longer than 200 characters is cut to 200, after the
    whitespace normalization, not before it."""
    parameters = ",\n        ".join(f"String parameter{index:02d}" for index in range(12))
    components = _analyze(
        {
            "Long.java": f"class Long {{\n    public void call(\n        {parameters}\n    ) {{}}\n}}\n"
        }
    )

    call = _callables(components, "java", "call")[0]
    assert len(call.attributes.signature) == 200
    assert call.attributes.signature.startswith("public void call(String parameter00")


def test_v1_legacy_signatures_keep_the_first_line():
    """V1 spaces keep the annotation-first signature, and their ids stay bare:
    changing either would move ids a legacy space already persisted."""
    java = _analyze({"Orders.java": JAVA_V1}, IdScheme.V1_STEM)
    places = _callables(java, "java", "place")
    orders = next(c for c in java if c.language == "java" and c.get_simple_name() == "Orders")

    assert {c.attributes.signature for c in places} == {"@Transactional"}
    assert orders.attributes.signature == "@Service"
    assert all("#" not in c.id for c in places)

    kotlin = _analyze({"Carts.kt": KOTLIN_V1}, IdScheme.V1_STEM)
    adds = _callables(kotlin, "kotlin", "add")
    carts = next(c for c in kotlin if c.language == "kotlin" and c.get_simple_name() == "Carts")

    assert {c.attributes.signature for c in adds} == {"@Transactional"}
    assert carts.attributes.signature == "@Service"
    assert all("#" not in c.id for c in adds)
