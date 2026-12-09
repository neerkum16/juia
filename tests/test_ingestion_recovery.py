"""Verify source-scoped ingestion recovery without downloading an ML model."""

import importlib.util
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]


class MemoryCollection:
    """Small implementation of the collection API used by the ingestion code."""

    def __init__(self):
        self.items = {}
        self.deleted_sources = []

    def get(self, where=None, include=None):
        selected = [(key, value) for key, value in self.items.items()
                    if where is None or value["metadata"].get("source") == where["source"]]
        return {"ids": [key for key, _ in selected],
                "metadatas": [dict(value["metadata"]) for _, value in selected]}

    def add(self, documents, embeddings, metadatas, ids):
        for key, document, metadata in zip(ids, documents, metadatas):
            if key in self.items:
                raise ValueError(f"Duplicate chunk ID: {key}")
            self.items[key] = {"document": document, "metadata": dict(metadata)}

    def delete(self, where):
        self.deleted_sources.append(where["source"])
        self.items = {
            key: value for key, value in self.items.items()
            if value["metadata"].get("source") != where["source"]
        }


class EmbeddingModel:
    def __init__(self, fail_on_call=None):
        self.calls = 0
        self.fail_on_call = fail_on_call

    def encode(self, texts, show_progress_bar=False):
        self.calls += 1
        if self.calls == self.fail_on_call:
            raise RuntimeError("Embedding interrupted")
        return types.SimpleNamespace(tolist=lambda: [[0.1, 0.2] for _ in texts])


class IngestionRecoveryTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location(
            "juia_ingestion_under_test", ROOT / "scripts" / "ingest_corpus.py",
        )
        self.ingest = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {
            "pypdf": types.SimpleNamespace(PdfReader=object),
            "chromadb": types.SimpleNamespace(),
            "sentence_transformers": types.SimpleNamespace(SentenceTransformer=object),
        }):
            spec.loader.exec_module(self.ingest)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.source = Path(self.temp.name) / "source.txt"
        self.source.write_text("First source text", encoding="utf-8")
        self.collection = MemoryCollection()
        self.model = EmbeddingModel()
        self.batch_patch = patch.object(self.ingest, "BATCH_SIZE", 2)
        self.batch_patch.start()
        self.addCleanup(self.batch_patch.stop)
        self.chunk_patch = patch.object(
            self.ingest, "split_text_into_chunks",
            side_effect=lambda text, *args: [f"{text}:chunk-{i}" for i in range(5)],
        )
        self.chunk_patch.start()
        self.addCleanup(self.chunk_patch.stop)

    def process(self, model=None):
        return self.ingest.process_one_document(
            self.collection, model or self.model, str(self.source), "source", "synthetic",
        )

    def test_interrupted_source_is_rebuilt_without_deleting_other_sources(self):
        self.collection.items["other"] = {
            "document": "unrelated", "metadata": {"source": "other"},
        }
        with self.assertRaisesRegex(RuntimeError, "interrupted"):
            self.process(EmbeddingModel(fail_on_call=2))
        self.assertEqual(len(self.collection.get(where={"source": "source"})["ids"]), 2)
        self.assertEqual(self.ingest.get_already_ingested_sources(self.collection), set())

        self.assertEqual(self.process(), 5)
        self.assertEqual(self.ingest.get_already_ingested_sources(self.collection), {"source"})
        self.assertEqual(self.collection.deleted_sources, ["source"])
        self.assertEqual(self.collection.items["other"]["document"], "unrelated")
        metadata = self.collection.get(where={"source": "source"})["metadatas"]
        self.assertEqual({item["chunk_index"] for item in metadata}, set(range(5)))

    def test_complete_unchanged_source_skips_embedding_and_writes(self):
        self.assertEqual(self.process(), 5)
        calls = self.model.calls
        self.assertEqual(self.process(), 0)
        self.assertEqual(self.model.calls, calls)
        self.assertEqual(self.collection.deleted_sources, [])

    def test_legacy_chunks_without_a_completion_manifest_are_rebuilt(self):
        self.collection.items["source_chunk_00000"] = {
            "document": "old partial data",
            "metadata": {"source": "source", "chunk_index": 0, "doc_type": "synthetic"},
        }
        self.assertEqual(self.ingest.get_already_ingested_sources(self.collection), set())
        self.assertEqual(self.process(), 5)
        self.assertEqual(self.collection.deleted_sources, ["source"])
        self.assertEqual(self.ingest.get_already_ingested_sources(self.collection), {"source"})

    def test_changed_source_is_rebuilt_even_if_old_chunks_were_complete(self):
        self.process()
        before = self.collection.get()["metadatas"][0]["document_fingerprint"]
        self.source.write_text("Changed source text", encoding="utf-8")
        self.assertEqual(self.process(), 5)
        after = self.collection.get()["metadatas"][0]["document_fingerprint"]
        self.assertNotEqual(before, after)
        self.assertEqual(self.collection.deleted_sources, ["source"])
        self.assertIn("Changed source text", self.collection.items["source_chunk_00000"]["document"])

    def test_changed_chunk_settings_invalidate_the_previous_manifest(self):
        self.process()
        before = self.collection.get()["metadatas"][0]["document_fingerprint"]
        with patch.object(self.ingest, "CHUNK_SIZE", self.ingest.CHUNK_SIZE + 100):
            self.assertEqual(self.process(), 5)
        after = self.collection.get()["metadatas"][0]["document_fingerprint"]
        self.assertNotEqual(before, after)

    def test_missing_duplicate_or_inconsistent_chunk_metadata_is_not_complete(self):
        self.process()
        complete = self.collection.get()
        self.assertTrue(self.ingest._complete_source_records(complete))
        variants = [
            {"ids": complete["ids"][:-1], "metadatas": complete["metadatas"][:-1]},
            {"ids": complete["ids"], "metadatas": [
                {**item, "chunk_index": 0} for item in complete["metadatas"]
            ]},
            {"ids": complete["ids"], "metadatas": [
                {**item, "document_fingerprint": "a" * 64} if index == 0 else item
                for index, item in enumerate(complete["metadatas"])
            ]},
            {"ids": complete["ids"], "metadatas": [
                {**item, "expected_chunks": 10} if index == 0 else item
                for index, item in enumerate(complete["metadatas"])
            ]},
        ]
        for index, records in enumerate(variants):
            with self.subTest(variant=index):
                self.assertFalse(self.ingest._complete_source_records(records))


if __name__ == "__main__":
    unittest.main()
