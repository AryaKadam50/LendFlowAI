"""Persistent local ChromaDB vector store with stable IDs and deterministic local embeddings."""
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

import chromadb
from chromadb.config import Settings as ChromaSettings
from sklearn.feature_extraction.text import HashingVectorizer

from backend.models.underwriting import PolicyClauseCitation

_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)
_SECTION_RE = re.compile(r"^##\s+Section\s+([A-Za-z0-9._-]+)\s*:\s*(.+)$", re.MULTILINE)


@dataclass
class PolicyChunk:
    """Parsed section chunk from a synthetic lending policy markdown document."""

    chunk_id: str
    policy_doc_id: str
    policy_title: str
    policy_version: str
    section_id: str
    section_title: str
    text: str


class LocalHashEmbeddingFunction:
    """Offline, zero-download deterministic embedding generator using scikit-learn HashingVectorizer."""

    def __init__(self, n_features: int = 256):
        self.vectorizer = HashingVectorizer(
            n_features=n_features,
            ngram_range=(1, 2),
            alternate_sign=False,
            norm="l2",
        )

    def embed(self, texts: List[str]) -> List[List[float]]:
        if not texts:
            return []
        matrix = self.vectorizer.transform(texts)
        return matrix.toarray().tolist()


def parse_policy_markdown(file_path: Path) -> List[PolicyChunk]:
    """Parse frontmatter metadata and Section headers into stable PolicyChunk objects."""
    raw = file_path.read_text(encoding="utf-8")
    meta: Dict[str, str] = {}
    body = raw
    fm_match = _FRONTMATTER_RE.match(raw)
    if fm_match:
        body = raw[fm_match.end() :]
        for line in fm_match.group(1).splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                meta[k.strip()] = v.strip()

    doc_id = meta.get("policy_doc_id", file_path.stem)
    title = meta.get("policy_title", file_path.stem)
    version = meta.get("policy_version", "v1.0")

    matches = list(_SECTION_RE.finditer(body))
    if not matches:
        chunk_id = f"{doc_id}::FULL::{version}"
        return [
            PolicyChunk(
                chunk_id=chunk_id,
                policy_doc_id=doc_id,
                policy_title=title,
                policy_version=version,
                section_id="FULL",
                section_title=title,
                text=body.strip(),
            )
        ]

    chunks: List[PolicyChunk] = []
    for idx, m in enumerate(matches):
        sec_id = m.group(1).strip()
        sec_title = m.group(2).strip()
        start = m.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(body)
        sec_body = body[start:end].strip()
        full_text = f"Section {sec_id}: {sec_title}\n{sec_body}"
        chunks.append(
            PolicyChunk(
                chunk_id=f"{doc_id}::{sec_id}::{version}",
                policy_doc_id=doc_id,
                policy_title=title,
                policy_version=version,
                section_id=sec_id,
                section_title=sec_title,
                text=full_text,
            )
        )
    return chunks


class PolicyVectorStore:
    """Persistent local ChromaDB store for synthetic demonstration lending policies."""

    COLLECTION_NAME = "demo_lending_policies"

    def __init__(
        self,
        persist_dir: str | Path = "./chroma_db",
        corpus_dir: str | Path = "./data/policies",
        embedding_fn: Optional[LocalHashEmbeddingFunction] = None,
    ):
        self.persist_dir = Path(persist_dir)
        self.persist_dir.mkdir(parents=True, exist_ok=True)
        self.corpus_dir = Path(corpus_dir)
        self.embedding_fn = embedding_fn or LocalHashEmbeddingFunction()

        self.client = chromadb.PersistentClient(
            path=str(self.persist_dir),
            settings=ChromaSettings(anonymized_telemetry=False),
        )
        self.collection = self.client.get_or_create_collection(
            name=self.COLLECTION_NAME,
            metadata={
                "hnsw:space": "cosine",
                "description": "Synthetic demonstration lending policies (NOT real regulatory policies)",
            },
        )

    def index_corpus(self, corpus_dir: Optional[str | Path] = None) -> int:
        """Index or upsert all policy markdown files with stable deterministic IDs."""
        target_dir = Path(corpus_dir) if corpus_dir is not None else self.corpus_dir
        if not target_dir.exists():
            raise FileNotFoundError(f"Policy corpus directory not found: {target_dir}")

        all_chunks: List[PolicyChunk] = []
        for md_file in sorted(target_dir.glob("*.md")):
            all_chunks.extend(parse_policy_markdown(md_file))

        if not all_chunks:
            return 0

        ids = [c.chunk_id for c in all_chunks]
        documents = [c.text for c in all_chunks]
        embeddings = self.embedding_fn.embed(documents)
        metadatas: List[Dict[str, Any]] = [
            {
                "policy_doc_id": c.policy_doc_id,
                "policy_title": c.policy_title,
                "policy_version": c.policy_version,
                "section_id": c.section_id,
                "section_title": c.section_title,
                "is_demonstration_policy": True,
            }
            for c in all_chunks
        ]

        self.collection.upsert(
            ids=ids,
            documents=documents,
            embeddings=embeddings,
            metadatas=metadatas,
        )
        return len(all_chunks)

    def ensure_indexed(self) -> int:
        """Index corpus if collection is currently empty."""
        if self.collection.count() == 0:
            return self.index_corpus()
        return self.collection.count()

    def search(
        self,
        query: str,
        n_results: int = 3,
        policy_doc_id: Optional[str] = None,
    ) -> List[PolicyClauseCitation]:
        """Retrieve relevant policy clauses with exact doc ID, section ID, and version citations."""
        total = self.collection.count()
        if total == 0 or not query.strip():
            return []

        where_filter = {"policy_doc_id": policy_doc_id} if policy_doc_id else None
        q_emb = self.embedding_fn.embed([query])
        results = self.collection.query(
            query_embeddings=q_emb,
            n_results=min(n_results, total),
            where=where_filter,
        )

        docs = (results.get("documents") or [[]])[0]
        metas = (results.get("metadatas") or [[]])[0]
        dists = (results.get("distances") or [[]])[0]

        citations: List[PolicyClauseCitation] = []
        for idx, excerpt in enumerate(docs):
            meta = metas[idx] if idx < len(metas) and metas[idx] else {}
            dist = dists[idx] if idx < len(dists) and dists[idx] is not None else 1.0
            sim = round(max(0.0, min(1.0, 1.0 - float(dist))), 4)
            citations.append(
                PolicyClauseCitation(
                    policy_doc_id=str(meta.get("policy_doc_id", "UNKNOWN")),
                    policy_title=str(meta.get("policy_title", "Unknown Policy")),
                    section_id=str(meta.get("section_id", "UNKNOWN")),
                    policy_version=str(meta.get("policy_version", "v1.0")),
                    excerpt=excerpt,
                    similarity_score=sim,
                )
            )
        return citations
