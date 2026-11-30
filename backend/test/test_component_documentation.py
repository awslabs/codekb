"""``ComponentAttributes.documentation`` is filled from the grammar's doc node.

A Javadoc, KDoc, JSDoc, C# or Rust doc comment precedes its declaration, so it
is a sibling node outside the component's lines; a Python docstring is the first
statement of the body. Before this was read, every language but Dart stored
``None``, so the relevance score, the catalog description and the business
context inventories never saw the documentation.

Each language test also carries a comment that must NOT be taken as
documentation: an ordinary line comment, a plain block comment, or a doc comment
separated from the declaration by a blank line.
"""

from pathlib import Path

import pytest

from src.core.tree_sitter_wrapper import TreeSitterWrapper

SUFFIX = {
    "python": ".py",
    "java": ".java",
    "kotlin": ".kt",
    "typescript": ".ts",
    "javascript": ".js",
    "csharp": ".cs",
    "rust": ".rs",
    "go": ".go",
}


def _components(tmp_path: Path, language: str, source: str) -> dict:
    """Parse one source file and index its components by bare name.

    Goes through ``TreeSitterWrapper`` — the production entry point — so the
    fixture exercises language detection, the parser registry and
    ``_create_component`` together.
    """
    wrapper = TreeSitterWrapper()
    if language not in wrapper.parsers:
        pytest.skip(f"{language} grammar not loaded in this environment")
    path = tmp_path / f"orders{SUFFIX[language]}"
    path.write_text(source, encoding="utf-8")
    result = wrapper.parse_file(path, language)
    return {component.get_simple_name(): component for component in result.components}


# ── Java ──────────────────────────────────────────────────────────────────

JAVA = """\
package shop;

/**
 * Places orders for the shop.
 */
public class Orders {
    /** Places one order and returns its number. */
    public int place(String sku) { return 1; }

    // Not a doc comment.
    public int cancel() { return 0; }

    /* A plain block comment, not Javadoc. */
    public int refund() { return 0; }

    /**
     * Separated by a blank line, so not documentation of `archive`.
     */

    public int archive() { return 0; }
}
"""


def test_java_javadoc_is_documentation(tmp_path: Path) -> None:
    components = _components(tmp_path, "java", JAVA)

    assert components["Orders"].attributes.documentation == (
        "/**\n * Places orders for the shop.\n */"
    )
    assert components["place"].attributes.documentation == (
        "/** Places one order and returns its number. */"
    )


def test_java_non_documentation_comments_are_ignored(tmp_path: Path) -> None:
    components = _components(tmp_path, "java", JAVA)

    assert components["cancel"].attributes.documentation is None
    assert components["refund"].attributes.documentation is None
    assert components["archive"].attributes.documentation is None


def test_java_documentation_does_not_move_component_lines(tmp_path: Path) -> None:
    """The Javadoc is a sibling, so the component still starts at `public`."""
    components = _components(tmp_path, "java", JAVA)

    assert components["Orders"].line_number == 6
    assert components["place"].line_number == 8


# ── Kotlin ────────────────────────────────────────────────────────────────

KOTLIN = """\
package shop

/** Keeps the items of one customer. */
class Carts {
    /** Adds an item. */
    fun add(sku: String) {}

    // Not a doc comment.
    fun remove(sku: String) {}

    /**
     * Separated by a blank line, so not documentation of `clear`.
     */

    fun clear() {}
}
"""


def test_kotlin_kdoc_is_documentation(tmp_path: Path) -> None:
    components = _components(tmp_path, "kotlin", KOTLIN)

    assert components["Carts"].attributes.documentation == (
        "/** Keeps the items of one customer. */"
    )
    assert components["add"].attributes.documentation == "/** Adds an item. */"


def test_kotlin_non_documentation_comments_are_ignored(tmp_path: Path) -> None:
    components = _components(tmp_path, "kotlin", KOTLIN)

    assert components["remove"].attributes.documentation is None
    assert components["clear"].attributes.documentation is None


# ── TypeScript ────────────────────────────────────────────────────────────

TYPESCRIPT = """\
/** Places one order. */
export function place(sku: string): number { return 1; }

// Not a doc comment.
export function cancel(sku: string): number { return 0; }

/**
 * Separated by a blank line, so not documentation of `archive`.
 */

export function archive(sku: string): number { return 0; }

/* A plain block comment, not JSDoc. */
function refund(sku: string): number { return 0; }

/** A cart. */
export class Cart {
  /** Adds an item. */
  add(sku: string): void {}

  // Not a doc comment.
  remove(sku: string): void {}
}
"""


def test_typescript_jsdoc_is_documentation(tmp_path: Path) -> None:
    """The JSDoc precedes `export`, which wraps the declaration node."""
    components = _components(tmp_path, "typescript", TYPESCRIPT)

    assert components["place"].attributes.documentation == "/** Places one order. */"
    assert components["Cart"].attributes.documentation == "/** A cart. */"
    assert components["add"].attributes.documentation == "/** Adds an item. */"


def test_typescript_non_documentation_comments_are_ignored(tmp_path: Path) -> None:
    components = _components(tmp_path, "typescript", TYPESCRIPT)

    assert components["cancel"].attributes.documentation is None
    assert components["archive"].attributes.documentation is None
    assert components["refund"].attributes.documentation is None
    assert components["remove"].attributes.documentation is None


def test_typescript_documentation_does_not_move_component_lines(tmp_path: Path) -> None:
    components = _components(tmp_path, "typescript", TYPESCRIPT)

    assert components["place"].line_number == 2
    assert components["Cart"].line_number == 17


# ── JavaScript ────────────────────────────────────────────────────────────

JAVASCRIPT = """\
/** Places one order. */
export function place(sku) { return 1; }

// Not a doc comment.
export function cancel(sku) { return 0; }

/** A cart. */
export class Cart {
  /** Adds an item. */
  add(sku) {}
}
"""


def test_javascript_jsdoc_is_documentation(tmp_path: Path) -> None:
    components = _components(tmp_path, "javascript", JAVASCRIPT)

    assert components["place"].attributes.documentation == "/** Places one order. */"
    assert components["Cart"].attributes.documentation == "/** A cart. */"
    assert components["add"].attributes.documentation == "/** Adds an item. */"
    assert components["cancel"].attributes.documentation is None


# ── Python ────────────────────────────────────────────────────────────────

PYTHON = '''\
"""Orders module."""


def place(sku):
    """Place one order."""
    return 1


def ship(order):
    """Ships one order.

    Keeps the customer informed.
    """
    return order


def cancel(sku):
    # Not a docstring.
    return 0


def refund(sku):
    value = 1
    """Not a docstring: not the first statement."""
    return value


class Cart:
    """Keeps the items of one customer."""

    def add(self, sku):
        """Adds an item."""
'''


def test_python_docstring_is_documentation(tmp_path: Path) -> None:
    components = _components(tmp_path, "python", PYTHON)

    assert components["place"].attributes.documentation == "Place one order."
    assert components["ship"].attributes.documentation == (
        "Ships one order.\n\nKeeps the customer informed."
    )
    assert components["Cart"].attributes.documentation == "Keeps the items of one customer."
    assert components["add"].attributes.documentation == "Adds an item."


def test_python_non_docstrings_are_ignored(tmp_path: Path) -> None:
    components = _components(tmp_path, "python", PYTHON)

    # A `#` comment and a string that is not the first statement are not docs.
    assert components["cancel"].attributes.documentation is None
    assert components["refund"].attributes.documentation is None


# ── C# ────────────────────────────────────────────────────────────────────

CSHARP = """\
namespace Shop
{
    /// <summary>Places orders.</summary>
    /// <remarks>For the shop.</remarks>
    public class Orders
    {
        /// <summary>Places one order.</summary>
        public int Place(string sku) { return 1; }

        // Not a doc comment.
        public int Cancel() { return 0; }

        /* A plain block comment, not C# documentation. */
        public int Refund() { return 0; }

        /// <summary>Separated by a blank line.</summary>

        public int Archive() { return 0; }
    }
}
"""


def test_csharp_xml_doc_lines_are_documentation(tmp_path: Path) -> None:
    components = _components(tmp_path, "csharp", CSHARP)

    assert components["Orders"].attributes.documentation == (
        "/// <summary>Places orders.</summary>\n/// <remarks>For the shop.</remarks>"
    )
    assert components["Place"].attributes.documentation == (
        "/// <summary>Places one order.</summary>"
    )


def test_csharp_non_documentation_comments_are_ignored(tmp_path: Path) -> None:
    components = _components(tmp_path, "csharp", CSHARP)

    assert components["Cancel"].attributes.documentation is None
    assert components["Refund"].attributes.documentation is None
    assert components["Archive"].attributes.documentation is None


# ── Rust ──────────────────────────────────────────────────────────────────

RUST = """\
/// Places one order.
pub fn place(sku: &str) -> i32 { 1 }

// Not a doc comment.
pub fn cancel(sku: &str) -> i32 { 0 }

//// Not a doc comment either.
pub fn refund(sku: &str) -> i32 { 0 }

/// Line one.
/// Line two.
pub fn ship(sku: &str) -> i32 { 1 }

/// Separated by a blank line.

pub fn archive(sku: &str) -> i32 { 0 }
"""


def test_rust_doc_lines_are_documentation(tmp_path: Path) -> None:
    components = _components(tmp_path, "rust", RUST)

    assert components["place"].attributes.documentation == "/// Places one order."
    assert components["ship"].attributes.documentation == "/// Line one.\n/// Line two."


def test_rust_non_documentation_comments_are_ignored(tmp_path: Path) -> None:
    components = _components(tmp_path, "rust", RUST)

    assert components["cancel"].attributes.documentation is None
    assert components["refund"].attributes.documentation is None
    assert components["archive"].attributes.documentation is None


# ── Go ────────────────────────────────────────────────────────────────────

GO = """\
package shop

// Place places one order.
// It returns the order number.
func Place(sku string) int { return 1 }

// Cancel cancels an order.
//
// It is idempotent.
func Cancel(sku string) int { return 0 }

// License is the license type.

func License() string { return "" }

// Cart keeps the items of one customer.
type Cart struct {
	SKU string
}
"""


def test_go_doc_lines_are_documentation(tmp_path: Path) -> None:
    components = _components(tmp_path, "go", GO)

    assert components["Place"].attributes.documentation == (
        "// Place places one order.\n// It returns the order number."
    )
    assert components["Cancel"].attributes.documentation == (
        "// Cancel cancels an order.\n//\n// It is idempotent."
    )
    # The doc comment precedes the `type` group the struct is extracted from.
    assert components["Cart"].attributes.documentation == (
        "// Cart keeps the items of one customer."
    )


def test_go_comment_separated_by_a_blank_line_is_ignored(tmp_path: Path) -> None:
    components = _components(tmp_path, "go", GO)

    assert components["License"].attributes.documentation is None
