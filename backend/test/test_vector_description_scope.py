"""Vector descriptions are read only for keys that belong to the queried space."""

from unittest.mock import patch

import pytest

from src.analysis.code_analyzer import CodeAnalyzer
from src.catalog.component_catalog import ComponentCatalog, SimpleBusinessBehaviorAnalyzer
from src.core.models import IdScheme
from src.service.codekb_service import CodeKBService
from src.service.vector_keys import vector_key_in_space


class FakeVectorClient:
    """Stands in for S3VectorsClient and records every call."""

    calls: list = []

    def get_vector(self, key):
        self.calls.append(("get_vector", key))
        return {"metadata": {"description": f"D({key})"}}

    def get_descriptions(self, keys):
        self.calls.append(("get_descriptions", list(keys)))
        return {k: f"D({k})" for k in keys}


@pytest.fixture
def store():
    FakeVectorClient.calls = []
    with patch("src.vector.s3_vectors_client.S3VectorsClient", FakeVectorClient):
        yield FakeVectorClient


# The methods do not use ``self``, so a plain object is enough.
SVC = object()


def test_key_from_another_space_returns_none_and_skips_the_store(store):
    assert CodeKBService.get_vector_description(SVC, "space-a", "space-b::m.f") is None
    assert store.calls == []


def test_key_of_the_space_is_read(store):
    assert CodeKBService.get_vector_description(SVC, "space-a", "space-a::m.f") == "D(space-a::m.f)"
    assert store.calls == [("get_vector", "space-a::m.f")]


def test_batched_read_drops_keys_from_other_spaces(store):
    ids = ["space-a::m.f", "space-b::m.g", "space-a::m.h"]
    result = CodeKBService.get_vector_descriptions(SVC, "space-a", ids)
    assert result == {"space-a::m.f": "D(space-a::m.f)", "space-a::m.h": "D(space-a::m.h)"}
    assert store.calls == [("get_descriptions", ["space-a::m.f", "space-a::m.h"])]


def test_batched_read_with_only_foreign_keys_does_not_call_the_store(store):
    assert CodeKBService.get_vector_descriptions(SVC, "space-a", ["space-b::m.f"]) == {}
    assert store.calls == []


def test_prefix_must_match_the_whole_space_id(store):
    assert CodeKBService.get_vector_description(SVC, "space-a", "space-ab::x") is None
    assert store.calls == []
    assert not vector_key_in_space("space-a", "space-a:x")


@pytest.mark.parametrize("scheme", [IdScheme.V1_STEM, IdScheme.V2_PATH])
def test_both_id_schemes_have_the_space_prefix(tmp_path, scheme):
    (tmp_path / "m.py").write_text(
        "def f():\n    return 1\n\n\nclass C:\n    def g(self):\n        return f()\n"
    )
    catalog = ComponentCatalog(SimpleBusinessBehaviorAnalyzer())
    kb = CodeAnalyzer(catalog).analyze_directory(tmp_path, "sp-1", id_scheme=scheme)
    assert kb.components
    for component in kb.components:
        assert vector_key_in_space("sp-1", component.id), component.id


@pytest.mark.parametrize("key", ["", None, 7, b"space-a::x", ["space-a::x"]])
def test_empty_and_non_string_keys_are_rejected(key):
    assert not vector_key_in_space("space-a", key)
