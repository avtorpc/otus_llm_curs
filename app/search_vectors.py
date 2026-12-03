import io
import json
import os
import sqlite3
from importlib.metadata import version
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from fastembed import ImageEmbedding, TextEmbedding
from PIL import Image, ImageOps

from search_sources import sha256


TEXT_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
IMAGE_MODEL = "Qdrant/clip-ViT-B-32-vision"
TEXT_DIM = 384
IMAGE_DIM = 512
BATCH_SIZE = 24


class Embeddings:
    def __init__(self):
        cache = Path(os.environ.get("EMBEDDING_CACHE_DIR", "/model-cache"))
        cache.mkdir(parents=True, exist_ok=True)
        self.model_dir = cache / "models"
        self.db = sqlite3.connect(cache / "vectors.sqlite3")
        self.db.execute("CREATE TABLE IF NOT EXISTS embeddings (key TEXT PRIMARY KEY, vector TEXT NOT NULL)")
        self.model_version = f"fastembed-{version('fastembed')}|pillow-{version('pillow')}|onnx-{version('onnxruntime')}"
        self.models = {}

    def vectors(self, points, kind):
        model_name, dimension, processing = {
            "text": (TEXT_MODEL, TEXT_DIM, "raw-text-v1"),
            "image": (IMAGE_MODEL, IMAGE_DIM, "exif-rgb-v1"),
        }[kind]
        keys = [f"{model_name}|{self.model_version}|{processing}|{point['hash']}" for point in points]
        cached = {}
        for key in dict.fromkeys(keys):
            row = self.db.execute("SELECT vector FROM embeddings WHERE key = ?", (key,)).fetchone()
            if row:
                cached[key] = json.loads(row[0])
        pending = {key: point for key, point in zip(keys, points) if key not in cached}
        if pending:
            if kind not in self.models:
                model_class = TextEmbedding if kind == "text" else ImageEmbedding
                self.models[kind] = model_class(model_name, cache_dir=str(self.model_dir), threads=2)
            inputs = [p["input"] for p in pending.values()] if kind == "text" else [self.open_image(p) for p in pending.values()]
            vectors = self.models[kind].embed(inputs, batch_size=BATCH_SIZE)
            for key, vector in zip(pending, vectors, strict=True):
                if vector.shape != (dimension,):
                    raise ValueError(f"Модель {model_name} вернула неожиданный размер вектора")
                cached[key] = vector.tolist()
            with self.db:
                self.db.executemany("INSERT OR REPLACE INTO embeddings VALUES (?, ?)",
                                    [(key, json.dumps(cached[key])) for key in pending])
        return [cached[key] for key in keys], len(points) - len(pending)

    @staticmethod
    def open_image(point):
        raw = point["input"].read_bytes()
        if sha256(raw) != point["hash"]:
            raise ValueError(f"Изображение {point['input'].name} изменилось во время индексации")
        with Image.open(io.BytesIO(raw)) as image:
            return ImageOps.exif_transpose(image).convert("RGB")


class Qdrant:
    def __init__(self):
        self.url = os.environ.get("QDRANT_URL", "http://qdrant:6333").rstrip("/")

    def request(self, method, path, body=None):
        data = json.dumps(body, ensure_ascii=False, allow_nan=False).encode() if body is not None else None
        request = Request(self.url + path, data=data, method=method, headers={"Content-Type": "application/json"})
        with urlopen(request, timeout=30) as response:
            return json.load(response)["result"]

    def collection(self, name):
        try:
            return self.request("GET", f"/collections/{name}")
        except HTTPError as error:
            if error.code == 404:
                return None
            raise

    def delete(self, name):
        try:
            self.request("DELETE", f"/collections/{name}")
        except HTTPError as error:
            if error.code != 404:
                raise

    def create(self, name, size, keyword_fields):
        self.request("PUT", f"/collections/{name}", {"vectors": {"size": size, "distance": "Cosine"}})
        for field in keyword_fields:
            self.request("PUT", f"/collections/{name}/index?wait=true", {"field_name": field, "field_schema": "keyword"})

    def upsert(self, name, points):
        self.request("PUT", f"/collections/{name}/points?wait=true", {"points": points})

    def count(self, name):
        return self.request("POST", f"/collections/{name}/points/count", {"exact": True})["count"]

    def validate(self, name, expected, dimension, sample):
        info = self.collection(name)
        if info is None or info["config"]["params"]["vectors"]["size"] != dimension or self.count(name) != expected:
            raise ValueError(f"Коллекция {name} не прошла проверку размера и количества точек")
        if sample:
            result = self.request("POST", f"/collections/{name}/points/query",
                                  {"query": sample, "limit": 1})
            if not result["points"]:
                raise ValueError(f"Коллекция {name} не вернула результат контрольного поиска")
