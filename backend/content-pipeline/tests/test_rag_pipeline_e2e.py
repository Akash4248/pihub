from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from app.content_pipeline.educational_chunker import EducationalChunkerV2
from app.retrieval_engine.educational_retrieval_engine import EducationalRetrievalEngine
from app.retrieval_engine.hybrid_chunk_store import HybridChunkStore
from shared.vector_store import upsert_chunks


class LongTextbookRagE2ETests(unittest.TestCase):
    def setUp(self) -> None:
        self.chunker = EducationalChunkerV2()
        self.engine = EducationalRetrievalEngine()
        self.base_metadata = {
            "grade": 10,
            "subject": "science",
            "chapter": "chemical_reactions_and_energy",
            "language": "english",
        }

    def _build_long_textbook(self) -> str:
        prose_a = " ".join(
            [
                "Green plants capture solar radiation inside chloroplasts and convert carbon dioxide and water into carbohydrates during daytime."
            ]
            * 12  # ~216 words (> 150 word repair threshold)
        )
        prose_b = " ".join(
            [
                "Relativistic mechanics connects rest mass and energy across nuclear reactions and high-velocity particle interactions."
            ]
            * 12  # ~180 words
        )
        prose_c = " ".join(
            [
                "In any right-angled triangle, the square of the hypotenuse equals the sum of the squares of the remaining two perpendicular sides."
            ]
            * 12  # ~252 words
        )
        return (
            "# Section 1.1 Photosynthesis\n\n"
            f"{prose_a}\n\n"
            "6CO2 + 6H2O -> C6H12O6 + 6O2\n\n"
            "# Section 1.2 Mass-Energy Equivalence\n\n"
            "E = mc^2\n\n"
            f"{prose_b}\n\n"
            "# Section 1.3 Pythagorean Relation\n\n"
            f"{prose_c}\n\n"
            "$$a^2 + b^2 = c^2$$\n"
        )

    def test_all_formulas_survive_long_textbook_chunking_and_repair(self) -> None:
        textbook = self._build_long_textbook()
        chunks = self.chunker.chunk_educational(textbook, self.base_metadata)

        all_text = "\n".join(c["text"] for c in chunks)
        self.assertIn("6CO2 + 6H2O -> C6H12O6 + 6O2", all_text)
        self.assertIn("E = mc^2", all_text)
        self.assertIn("$$a^2 + b^2 = c^2$$", all_text)

        formula_chunks = [c for c in chunks if c["metadata"].get("chunk_type") == "formula"]
        self.assertGreaterEqual(len(formula_chunks), 3)

    def test_end_to_end_qdrant_payload_and_hybrid_retrieval(self) -> None:
        textbook = self._build_long_textbook()
        chunks = self.chunker.chunk_educational(textbook, self.base_metadata)

        # 1. Verify Qdrant upsert payload receives every formula chunk intact
        import shared.vector_store as vector_store

        fake_qdrant = MagicMock()
        texts = [c["text"] for c in chunks]
        metadatas = [c["metadata"] for c in chunks]
        embeddings = [[0.1] * 8 for _ in chunks]

        orig_qmodels = vector_store.qmodels
        if orig_qmodels is None:
            class _PointStruct:
                def __init__(self, id, vector, payload):
                    self.id = id
                    self.vector = vector
                    self.payload = payload

            class _QModels:
                PointStruct = _PointStruct

            vector_store.qmodels = _QModels

        try:
            point_ids = upsert_chunks(fake_qdrant, "test_collection", embeddings, texts, metadatas)
        finally:
            vector_store.qmodels = orig_qmodels

        self.assertEqual(len(point_ids), len(chunks))
        fake_qdrant.upsert.assert_called()

        upserted_texts = []
        for call in fake_qdrant.upsert.call_args_list:
            points = call.kwargs.get("points") if "points" in call.kwargs else call.args[1]
            for pt in points:
                upserted_texts.append(pt.payload["text"])
        joined_upserted = "\n".join(upserted_texts)
        self.assertIn("6CO2 + 6H2O -> C6H12O6 + 6O2", joined_upserted)
        self.assertIn("E = mc^2", joined_upserted)
        self.assertIn("$$a^2 + b^2 = c^2$$", joined_upserted)

        # 2. Verify HybridChunkStore + EducationalRetrievalEngine retrieves formula on query
        with tempfile.TemporaryDirectory() as tmp:
            store = HybridChunkStore(
                snapshot_path=Path(tmp) / "hybrid.json",
                model_name="hash-fallback",
                device="cpu",
            )
            store.upsert(chunks, vectors=embeddings)
            hits = store.search(
                query="What is the photosynthesis formula 6CO2 + 6H2O?",
                limit=10,
            )
            ranked = self.engine.rank(
                query="What is the photosynthesis formula 6CO2 + 6H2O?",
                hits=hits,
                limit=5,
                routed_filters={"subject": "science"},
                inferred_subject="science",
                inferred_topics=["solar radiation", "section 1.1 photosynthesis"],
                prerequisite_topics=[],
                related_topics=[],
            )
            self.assertTrue(ranked)
            self.assertTrue(any("6CO2 + 6H2O" in item["text"] for item in ranked))
            # Verify keyword/topic matching is active (non-zero topic_score on matching chunks)
            self.assertTrue(any(item["ranking_debug"]["topic_band"] == "exact_topic" for item in ranked))

    def test_adaptive_floor_preserves_multi_passage_recall(self) -> None:
        hits = [
            {"id": "h1", "score": 0.90, "payload": {"text": "Photosynthesis uses light energy in chloroplasts.", "subject": "science", "chunk_type": "explanation"}},
            {"id": "h2", "score": 0.50, "payload": {"text": "Stomata allow carbon dioxide to enter the leaf.", "subject": "science", "chunk_type": "explanation"}},
            {"id": "h3", "score": 0.48, "payload": {"text": "Water is transported from roots through xylem vessels.", "subject": "science", "chunk_type": "explanation"}},
            {"id": "h4", "score": 0.05, "payload": {"text": "Unrelated noise fragment.", "subject": "history", "chunk_type": "explanation"}},
        ]
        ranked = self.engine.rank(
            query="photosynthesis",
            hits=hits,
            limit=5,
            routed_filters={"subject": "science"},
            inferred_subject="science",
            inferred_topics=[],
            prerequisite_topics=[],
            related_topics=[],
        )
        returned_ids = [r["id"] for r in ranked]
        self.assertEqual(returned_ids, ["h1", "h2", "h3"])
        self.assertNotIn("h4", returned_ids)
