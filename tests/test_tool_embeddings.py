"""Phase 2 step 1: cached vectors for the advertised tool catalog.

Run: python -m unittest tests.test_tool_embeddings -v

The embedder is always injected except in the one real-model test, so the suite
never pays for torch. That test is skipped unless the model rag_tool already
uses is cached locally, and it loads with local_files_only so a cold machine
skips rather than downloads ninety megabytes mid-sweep.
"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import tool_embeddings


class _Spec:
    """The two fields the index is allowed to care about."""

    def __init__(self, name, description):
        self.name = name
        self.description = description


SPECS = [
    _Spec("files", "Read, search, write and move files on this machine."),
    _Spec("web", "Fetch a URL and search the public web."),
    _Spec("memory", "Save and recall long-term facts about the user."),
    _Spec("execute_python", "Run Python in a sandbox and report the output."),
]


class FakeEmbedder:
    """Deterministic stemmed bag-of-tokens vectors; records what it was asked to encode.

    The 4-char stem is what makes this usable as a stand-in: "file" and "files"
    have to land in one bucket or the ranking tests assert on tokenization noise
    instead of on cosine order.
    """

    def __init__(self, dim=16):
        self.dim = dim
        self.calls = []

    def encode(self, texts, **kwargs):
        texts = list(texts)
        self.calls.append(texts)
        return [self._vec(t) for t in texts]

    def _vec(self, text):
        out = [0.0] * self.dim
        for token in text.lower().replace(",", " ").replace(".", " ").split():
            stem = "".join(ch for ch in token if ch.isalnum())[:4]
            if stem:
                out[sum(stem.encode()) % self.dim] += 1.0
        return out


def _specs(*pairs):
    return [_Spec(n, d) for n, d in pairs]


class CatalogHashTests(unittest.TestCase):
    def test_hash_is_stable_for_the_same_catalog(self):
        self.assertEqual(tool_embeddings.catalog_hash(SPECS),
                         tool_embeddings.catalog_hash(SPECS))

    def test_hash_changes_when_a_description_changes(self):
        moved = _specs(("files", "Now also deletes files without asking."))
        same_name = _specs(("files", "Read, search, write and move files on this machine."))
        self.assertNotEqual(tool_embeddings.catalog_hash(same_name),
                            tool_embeddings.catalog_hash(moved))

    def test_hash_changes_when_a_name_changes(self):
        self.assertNotEqual(
            tool_embeddings.catalog_hash(_specs(("files", "x"))),
            tool_embeddings.catalog_hash(_specs(("fileops", "x"))))

    def test_hash_ignores_catalog_order(self):
        self.assertEqual(tool_embeddings.catalog_hash(SPECS),
                         tool_embeddings.catalog_hash(list(reversed(SPECS))))


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tool_index_")
        self.path = os.path.join(self.tmp, "tool_index.json")

    def tearDown(self):
        for name in os.listdir(self.tmp):
            os.remove(os.path.join(self.tmp, name))
        os.rmdir(self.tmp)

    def test_build_embeds_every_advertised_row(self):
        fake = FakeEmbedder()
        tool_embeddings.get_index(SPECS, embedder=fake, path=self.path)
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(sorted(fake.calls[0]), sorted(s.description for s in SPECS))

    def test_saved_index_is_reused_without_embedding_again(self):
        tool_embeddings.get_index(SPECS, embedder=FakeEmbedder(), path=self.path)
        second = FakeEmbedder()
        index = tool_embeddings.get_index(SPECS, embedder=second, path=self.path)
        self.assertEqual(second.calls, [])
        self.assertEqual(sorted(index.names), sorted(s.name for s in SPECS))

    def test_a_renamed_tool_invalidates_the_cache(self):
        tool_embeddings.get_index(SPECS, embedder=FakeEmbedder(), path=self.path)
        renamed = _specs(("files", SPECS[0].description),
                         ("web", SPECS[1].description),
                         ("memory", SPECS[2].description),
                         ("shell", SPECS[3].description))
        fake = FakeEmbedder()
        tool_embeddings.get_index(renamed, embedder=fake, path=self.path)
        self.assertEqual(len(fake.calls), 1)

    def test_a_rewritten_description_invalidates_the_cache(self):
        tool_embeddings.get_index(SPECS, embedder=FakeEmbedder(), path=self.path)
        edited = _specs(("files", "A different promise entirely."),
                        ("web", SPECS[1].description),
                        ("memory", SPECS[2].description),
                        ("execute_python", SPECS[3].description))
        fake = FakeEmbedder()
        tool_embeddings.get_index(edited, embedder=fake, path=self.path)
        self.assertEqual(len(fake.calls), 1)

    def test_unreadable_cache_is_rebuilt_not_fatal(self):
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write("this is not json")
        fake = FakeEmbedder()
        index = tool_embeddings.get_index(SPECS, embedder=fake, path=self.path)
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(sorted(index.names), sorted(s.name for s in SPECS))

    def test_cache_is_json_holding_the_catalog_hash(self):
        digest = tool_embeddings.catalog_hash(SPECS)
        tool_embeddings.get_index(SPECS, embedder=FakeEmbedder(), path=self.path)
        with open(self.path, encoding="utf-8") as fh:
            payload = json.load(fh)
        self.assertEqual(payload["catalog_hash"], digest)
        self.assertEqual(sorted(payload["vectors"]), sorted(s.name for s in SPECS))


class RankingTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeEmbedder()
        self.index = tool_embeddings.get_index(SPECS, embedder=self.fake,
                                               path=tempfile.mktemp(prefix="tool_index_") + ".json")

    def tearDown(self):
        path = getattr(self.index, "path", None)
        if path and os.path.exists(path):
            os.remove(path)

    def test_a_files_request_ranks_files_first(self):
        top = self.index.top_k("read the file", embedder=self.fake, k=1)
        self.assertEqual(top, ["files"])

    def test_k_limits_the_result_and_respects_catalog_size(self):
        self.assertEqual(len(self.index.top_k("web", embedder=self.fake, k=2)), 2)
        self.assertEqual(len(self.index.top_k("web", embedder=self.fake, k=99)), len(SPECS))

    def test_names_never_repeat(self):
        top = self.index.top_k("files", embedder=self.fake, k=99)
        self.assertEqual(len(top), len(set(top)))

    def test_k_below_one_exposes_nothing(self):
        self.assertEqual(self.index.top_k("files", embedder=self.fake, k=0), [])


class RealEmbedderTests(unittest.TestCase):
    """Proves the production embedder path is wired, without ever downloading."""

    def setUp(self):
        try:
            from huggingface_hub import constants
            from sentence_transformers import SentenceTransformer
        except Exception:
            self.skipTest("sentence-transformers not importable")
        cache = os.path.join(constants.HF_HUB_CACHE,
                             "models--sentence-transformers--all-MiniLM-L6-v2")
        if not os.path.isdir(cache):
            self.skipTest("all-MiniLM-L6-v2 is not cached locally")
        self.model = SentenceTransformer("all-MiniLM-L6-v2", local_files_only=True)

    def test_real_vectors_separate_files_from_web(self):
        specs = _specs(("files", "Read, search, write and move files on this machine."),
                       ("web", "Fetch a URL and search the public web for current information."))
        index = tool_embeddings.get_index(specs, embedder=self.model,
                                          path=tempfile.mktemp(prefix="tool_index_") + ".json")
        top = index.top_k("open my notes file and read it", embedder=self.model, k=1)
        self.assertEqual(top, ["files"])


class PayloadShapeTests(unittest.TestCase):
    """native_tools.build_specs hands step 2 dicts, not ToolSpec objects.

    Reading a name off a dict with getattr silently yields "", which would embed
    empty text for every row and still "pass". These tests pin that the payload
    shape is real input and that an unreadable row raises instead.
    """

    def test_dict_rows_from_build_specs_are_embedded(self):
        rows = [{"name": "files", "description": "Read and write files."},
                {"name": "web", "description": "Fetch a URL."}]
        fake = FakeEmbedder()
        index = tool_embeddings.get_index(rows, embedder=fake,
                                          path=tempfile.mktemp(prefix="tool_index_") + ".json")
        self.assertEqual(sorted(fake.calls[0]),
                         ["Fetch a URL.", "Read and write files."])
        top = index.top_k("read a file", embedder=fake, k=1)
        self.assertEqual(top, ["files"])

    def test_dict_and_object_catalogs_hash_the_same(self):
        digest = tool_embeddings.catalog_hash(SPECS)
        as_dicts = [{"name": s.name, "description": s.description} for s in SPECS]
        self.assertEqual(tool_embeddings.catalog_hash(as_dicts), digest)

    def test_nested_payload_rows_from_the_tools_array_are_read(self):
        """build_specs emits {"type":"function","function":{...}}, the real array shape.

        Step 3 must make the prompt text and this array agree, so the index has to
        be able to read the array it is being asked to prune.
        """
        rows = [{"type": "function",
                 "function": {"name": "files", "description": "Read and write files.",
                              "parameters": {}}},
                {"type": "function",
                 "function": {"name": "web", "description": "Fetch a URL.",
                              "parameters": {}}}]
        fake = FakeEmbedder()
        index = tool_embeddings.get_index(rows, embedder=fake,
                                          path=tempfile.mktemp(prefix="tool_index_") + ".json")
        self.assertEqual(sorted(fake.calls[0]),
                         ["Fetch a URL.", "Read and write files."])
        self.assertEqual(index.top_k("write a file", embedder=fake, k=1), ["files"])
        self.assertEqual(tool_embeddings.catalog_hash(rows),
                         tool_embeddings.catalog_hash(
                             [{"name": "web", "description": "Fetch a URL."},
                              {"name": "files", "description": "Read and write files."}]))

    def test_nested_payload_without_a_name_raises(self):
        with self.assertRaises(ValueError):
            tool_embeddings.catalog_hash(
                [{"type": "function", "function": {"description": "no name"}}])

    def test_a_row_with_no_readable_name_raises(self):
        with self.assertRaises(ValueError):
            tool_embeddings.catalog_hash([object()])

    def test_a_row_with_no_description_is_still_addressable(self):
        index = tool_embeddings.get_index([{"name": "bare"}], embedder=FakeEmbedder(),
                                          path=tempfile.mktemp(prefix="tool_index_") + ".json")
        self.assertEqual(index.names, ["bare"])


if __name__ == "__main__":
    unittest.main()
