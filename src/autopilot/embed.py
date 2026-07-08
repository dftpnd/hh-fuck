"""Локальные эмбеддинги (sentence-transformers) для подбора вакансий под резюме.

Модель многоязычная (русский ok), грузится ЛЕНИВО один раз при первом encode —
чтобы модули, которым эмбеддинги не нужны (чат, логин), не тянули torch/модель.
Векторы нормируем при кодировании, поэтому косинус = скалярное произведение.
Эмбеддинг вакансии кэшируем в БД (BLOB float32) — считаем один раз при скане.
"""
from __future__ import annotations

import numpy as np
from loguru import logger

# Многоязычная модель (ru/en), 384-мерная, без quirks с префиксами query/passage.
DEFAULT_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"


class Embedder:
    """Обёртка над SentenceTransformer с ленивой загрузкой модели.

    device по умолчанию 'cpu': эмбеддинги не должны конкурировать за видеопамять с
    локальным LLM (батч коротких текстов и на CPU быстр). EMBED_DEVICE=cuda — если
    GPU свободен и хочется быстрее.
    """

    def __init__(self, model_name: str = DEFAULT_MODEL, device: str = "cpu") -> None:
        self._model_name = model_name
        self._device = device
        self._model = None  # грузим при первом обращении

    def _ensure(self):
        if self._model is None:
            from sentence_transformers import SentenceTransformer

            logger.info(
                "Загружаю модель эмбеддингов: {} (device={})",
                self._model_name, self._device,
            )
            self._model = SentenceTransformer(self._model_name, device=self._device)
        return self._model

    def encode(self, texts: list[str]) -> np.ndarray:
        """Векторы (float32, L2-нормированные) для списка текстов. Пустой список — (0, d)."""
        if not texts:
            return np.empty((0, 0), dtype=np.float32)
        model = self._ensure()
        vecs = model.encode(
            texts, normalize_embeddings=True, convert_to_numpy=True, show_progress_bar=False
        )
        return vecs.astype(np.float32)

    def encode_one(self, text: str) -> np.ndarray:
        """Вектор одного текста (float32, нормированный)."""
        return self.encode([text])[0]


def to_blob(vec: np.ndarray) -> bytes:
    """Вектор -> BLOB для хранения в sqlite."""
    return np.asarray(vec, dtype=np.float32).tobytes()


def from_blob(blob: bytes) -> np.ndarray:
    """BLOB из sqlite -> вектор."""
    return np.frombuffer(blob, dtype=np.float32)


def cosine_scores(query: np.ndarray, matrix: np.ndarray) -> np.ndarray:
    """Косинус между query (d,) и каждой строкой matrix (n, d). Векторы нормированы,
    поэтому это просто скалярные произведения. Возвращает (n,) в диапазоне ~[-1, 1]."""
    if matrix.size == 0:
        return np.empty((0,), dtype=np.float32)
    return matrix @ query
