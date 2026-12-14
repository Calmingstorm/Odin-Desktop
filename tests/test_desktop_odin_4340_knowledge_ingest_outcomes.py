"""Gist M7 — a dedup skip is not an ingestion failure.

`KnowledgeStore.ingest` reported every duplicate/near-duplicate skip as ``0``,
which a caller can only read as "nothing durable was written". `BulkImporter`
then mapped ``<= 0`` onto a durability error, so re-importing stored content
surfaced as a failed import (HTTP 500 / failed batch counts).

These tests pin the typed outcome (stored / unchanged / duplicate / conflict /
failure), the operator ruling that re-ingesting stored content reports
"already stored, unchanged", and that a plain ``int`` from an older store or a
test double still behaves exactly as before.
"""
from __future__ import annotations

from src.knowledge.store import (
    INGEST_DUPLICATE,
    INGEST_STORED,
    INGEST_UNCHANGED,
    VECTOR_DIM,
    KnowledgeStore,
)
from src.search.fts import FullTextIndex

SHORT_DOC = "Hello world, this is a test document."


def _store(tmp_path) -> KnowledgeStore:
    fts = FullTextIndex(str(tmp_path / "fts.db"))
    return KnowledgeStore(str(tmp_path / "knowledge.db"), fts_index=fts)


def _long_doc(seed: str = "alpha", paragraphs: int = 20) -> str:
    para = f"This is paragraph about {seed}. " * 40
    return "\n\n".join([f"Paragraph {i}: {para}" for i in range(paragraphs)])


def _close(store: KnowledgeStore) -> None:
    fts = store._fts
    store.close()
    if fts is not None and fts._conn is not None:
        fts._conn.close()


# ---------------------------------------------------------------------------
# The outcome type keeps the int contract
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Store-level outcomes
# ---------------------------------------------------------------------------


class TestStoreOutcomes:


    async def test_one_chunk_shared_with_a_source_that_repeats_it_is_stored(self, tmp_path):
        # The source repeats a boilerplate chunk; the new document shares only
        # that one chunk. Stored rows used to count once per copy (90%).
        from src.knowledge.store import CHUNK_SIZE

        def para(text: str) -> str:
            return (text + " ") * ((CHUNK_SIZE - 50) // (len(text) + 1))

        store = _store(tmp_path)
        try:
            source = "\n\n".join([para("boilerplate")] * 9 + [para("alpha")])
            assert int(await store.ingest(source, "a.md")) > 0
            other = "\n\n".join([para("boilerplate")] + [para(f"bravo{i}") for i in range(9)])
            outcome = await store.ingest(other, "b.md")
            assert outcome.status == INGEST_STORED and int(outcome) > 0
        finally:
            _close(store)


# ---------------------------------------------------------------------------
# Importer mapping
# ---------------------------------------------------------------------------


class _CountingEmbedder:
    def __init__(self):
        self.calls = 0

    async def embed(self, _text):
        self.calls += 1
        return [0.1] * VECTOR_DIM


class TestSameSourceCorrection:
    """#780: the duplicate hash ignores letter case; a source's own snapshot does not."""

    async def test_case_only_correction_replaces_the_stored_text(self, tmp_path):
        store = _store(tmp_path)
        embedder = _CountingEmbedder()
        try:
            first = await store.ingest("The config key is EnableTLS.", "deploy.md", embedder)
            second = await store.ingest("The config key is enableTLS.", "deploy.md", embedder)

            assert (first.status, second.status) == (INGEST_STORED, INGEST_STORED)
            assert int(second) == int(first) == 1
            assert embedder.calls == 2
            assert store.get_source_snapshot("deploy.md") == "The config key is enableTLS."
            rows = store._fts.get_knowledge_source_rows("deploy.md")
            assert [row[1] for row in rows] == ["The config key is enableTLS."]
            hits = store._fts.search_knowledge("enabletls")
            assert [hit["source"] for hit in hits] == ["deploy.md"]
            assert "enableTLS" in hits[0]["content"]
            assert "EnableTLS" not in hits[0]["content"]
            assert [v["version"] for v in store.get_versions("deploy.md")] == [2, 1]
        finally:
            _close(store)

    async def test_exact_repeat_and_whitespace_only_change_stay_unchanged(self, tmp_path):
        store = _store(tmp_path)
        embedder = _CountingEmbedder()
        try:
            first = await store.ingest("The config key is EnableTLS.", "deploy.md", embedder)
            again = await store.ingest("The config key is EnableTLS.", "deploy.md", embedder)
            padded = await store.ingest(
                "\n  The config key is EnableTLS.  \n", "deploy.md", embedder
            )

            assert again.status == padded.status == INGEST_UNCHANGED
            assert int(again) == int(padded) == int(first)
            assert again.duplicate_of == padded.duplicate_of == "deploy.md"
            assert embedder.calls == 1
            assert len(store.get_versions("deploy.md")) == 1
        finally:
            _close(store)

    async def test_correction_wins_over_other_owners_of_the_same_text(self, tmp_path):
        store = _store(tmp_path)
        try:
            await store.ingest("The config key is EnableTLS.", "a.md")
            copy = await store.ingest("The config key is EnableTLS.", "b.md", dedup=False)
            assert copy.status == INGEST_STORED

            fixed_b = await store.ingest("The config key is enableTLS.", "b.md")
            fixed_a = await store.ingest("The config key is enableTLS.", "a.md")

            assert (fixed_b.status, fixed_a.status) == (INGEST_STORED, INGEST_STORED)
            assert store.get_source_snapshot("a.md") == "The config key is enableTLS."
            assert store.get_source_snapshot("b.md") == "The config key is enableTLS."
        finally:
            _close(store)

    async def test_an_ordinary_update_reads_the_old_snapshot_once(self, tmp_path):
        # Only the write path reads the previous snapshot (for the version
        # diff); the same-source check stays off the full text for a new document.
        store = _store(tmp_path)
        try:
            await store.ingest("The config key is EnableTLS.", "deploy.md")
            reads = []
            original = store.get_source_snapshot

            def counting(source):
                reads.append(source)
                return original(source)

            store.get_source_snapshot = counting
            updated = await store.ingest("The config key is now RequireTLS.", "deploy.md")

            assert updated.status == INGEST_STORED
            assert reads == ["deploy.md"]
        finally:
            _close(store)

    async def test_case_variant_under_another_source_is_still_a_duplicate(self, tmp_path):
        store = _store(tmp_path)
        try:
            await store.ingest("The config key is EnableTLS.", "a.md")
            other = await store.ingest("The config key is enableTLS.", "b.md")
            assert other.status == INGEST_DUPLICATE
            assert other.duplicate_of == "a.md"
            assert store.get_source_snapshot("a.md") == "The config key is EnableTLS."
        finally:
            _close(store)


