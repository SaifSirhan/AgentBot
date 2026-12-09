"""Cached embeddings for the advertised tool catalog (roadmap Phase 2, step 1).

The index is keyed by a content hash of the catalog, so a renamed or reworded
tool rebuilds rather than serving stale vectors. Nothing here decides what a
turn exposes; that is prompt_router's job in step 2.

Twenty-seven rows is a few hundred cosine products, so this stores plain JSON
rather than a second Chroma collection: rag_tool needs an ANN index over
thousands of chunks and this does not.
"""

import hashlib
import json
import logging
import math
import os

log = logging.getLogger(__name__)

CACHE_VERSION = 1


def _row(spec):
    """(name, description) from either a ToolSpec or a build_specs dict.

    A row with no readable name raises: silently reading "" would embed empty
    text for every tool and still return a plausible-looking ranking.
    """
    if isinstance(spec, dict):
        inner = spec.get("function")
        source = inner if isinstance(inner, dict) else spec
        name = source.get("name") or ""
        desc = source.get("description") or ""
    else:
        name = getattr(spec, "name", "") or ""
        desc = getattr(spec, "description", "") or ""
    if not name:
        raise ValueError("tool row has no readable name (%s)" % type(spec).__name__)
    return name, desc


def catalog_hash(specs):
    """A digest of which tools exist and what they promise, order-independent."""
    rows = sorted(_row(s) for s in specs)
    blob = "\x1e".join("%s\x1f%s" % (name, desc) for name, desc in rows)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _cosine(a, b):
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if not na or not nb:
        return 0.0
    return dot / (na * nb)


def _default_path():
    import config
    return config.memory_path("tool_index.json")


def _default_embedder():
    from rag_tool import MODEL_NAME
    from sentence_transformers import SentenceTransformer
    # local_files_only: a cold machine must not start a download mid-turn.
    return SentenceTransformer(MODEL_NAME, local_files_only=True)


def _read(path, digest):
    try:
        with open(path, encoding="utf-8") as fh:
            payload = json.load(fh)
    except (OSError, ValueError):
        return None
    if payload.get("version") != CACHE_VERSION:
        return None
    if payload.get("catalog_hash") != digest:
        return None
    vectors = payload.get("vectors")
    if not isinstance(vectors, dict) or not vectors:
        return None
    return payload


class ToolIndex:
    def __init__(self, catalog_hash, model_name, vectors, path=None, embedder=None):
        self.catalog_hash = catalog_hash
        self.model_name = model_name
        self.vectors = vectors
        self.names = list(vectors)
        self.path = path
        self.embedder = embedder

    def save(self, path=None):
        path = path or self.path
        if not path:
            return
        payload = {
            "version": CACHE_VERSION,
            "catalog_hash": self.catalog_hash,
            "model_name": self.model_name,
            "vectors": self.vectors,
        }
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
        os.replace(tmp, path)

    def top_k(self, query, embedder=None, k=12):
        """The k tool names whose descriptions sit closest to `query`."""
        if k <= 0:
            return []
        embedder = embedder or self.embedder or _default_embedder()
        self.embedder = embedder
        encoded = embedder.encode([query])
        q = list(encoded[0])
        scored = sorted(
            ((-_cosine(q, vec), name) for name, vec in self.vectors.items()),
        )
        return [name for _, name in scored[:k]]


def get_index(specs, embedder=None, path=None, model_name=None):
    """Vectors for exactly the given specs, rebuilt only when the catalog changed."""
    digest = catalog_hash(specs)
    path = path or _default_path()
    cached = _read(path, digest)
    if cached is not None:
        return ToolIndex(digest, cached.get("model_name", ""), cached["vectors"],
                         path=path, embedder=embedder)
    if embedder is None:
        embedder = _default_embedder()
    rows = embedder.encode([_row(s)[1] for s in specs])
    vectors = {}
    for spec, row in zip(specs, rows):
        vectors[_row(spec)[0]] = [float(x) for x in row]
    index = ToolIndex(digest, model_name or type(embedder).__name__, vectors,
                      path=path, embedder=embedder)
    index.save()
    return index
