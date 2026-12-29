"""Implicit annotation-handler links: the language-agnostic contract.

Frameworks run code for an annotation (or decorator, attribute) without any
call in the annotated method's body: a Spring aspect's advice for
``@Around("@annotation(X)")``, a Python decorator, a NestJS guard. CodeKB
records such a link from the annotated method to the in-repo handler in a
relation of its own, ``KnowledgeBase.annotation_handlers``
(``{method_id: [(handler_id, line), ...]}``), never in the call graph. Only
labeled tool outputs read it (``advised_by`` / ``advises``, annotation trace
steps, labeled handler nodes in the graph tool); summarization does not.

Contract for a language adapter:

- It is a callable ``adapter(components, get_tree)`` that receives the
  components of one language and ``get_tree(component)``, which returns the
  parsed tree-sitter root of a component's file (shared with the call-graph
  pass, so files are not re-parsed).
- It returns ``(annotated_method_id, handler_id, line)`` triples, ``line``
  being the annotation usage's line in the annotated method's file. Nothing
  else: de-duplication and ordering are done here.
- A link means "this handler may apply to this method". An adapter returns a
  triple only for shapes it recognizes and refuses everything else; a
  missing link is normal and never an error.

Register an adapter in ``_adapters`` with the ``Component.language`` it
serves; a language may have several adapters. An adapter that raises loses
its links for that run (logged), never the call graph.
"""

from typing import Any, Callable, Dict, Iterable, List, NamedTuple, Sequence, Tuple

from ..core.logging_utils import get_logger
from ..core.models import Component

logger = get_logger(__name__)

AnnotationLink = Tuple[str, str, int]  # (annotated_method_id, handler_id, line)
AnnotationHandlerAdapter = Callable[
    [Sequence[Component], Callable[[Component], Any]], Iterable[AnnotationLink]
]


class Adapter(NamedTuple):
    language: str  # the Component.language it serves
    resolve: AnnotationHandlerAdapter


def _adapters() -> List[Adapter]:
    """The registered adapters, imported lazily."""
    from .spring_annotation_resolver import resolve_spring_annotation_handlers

    return [Adapter("java", resolve_spring_annotation_handlers)]


def resolve_annotation_handlers(
    components: Sequence[Component], get_tree: Callable[[Component], Any]
) -> Dict[str, List[Tuple[str, int]]]:
    """Run every adapter and return ``{method_id: [(handler_id, line), ...]}``.

    One link per (method, handler), at the first usage line; self-links are
    dropped. Methods and handlers are sorted, so the result does not depend
    on component order.
    """
    lines: Dict[Tuple[str, str], int] = {}
    for adapter in _adapters():
        scoped = [c for c in components if c.language == adapter.language]
        if not scoped:
            continue
        try:
            triples = list(adapter.resolve(scoped, get_tree))
        except Exception as exc:
            logger.warning(f"Annotation-handler adapter for {adapter.language} failed: {exc}")
            continue
        for method_id, handler_id, line in triples:
            if method_id == handler_id:
                continue
            key = (method_id, handler_id)
            if key not in lines or line < lines[key]:
                lines[key] = line
    links: Dict[str, List[Tuple[str, int]]] = {}
    for (method_id, handler_id), line in sorted(lines.items()):
        links.setdefault(method_id, []).append((handler_id, line))
    return links
