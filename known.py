"""Words the player already knows: never shown again in hard-word mode. Saved in known_words.json."""
import json
from pathlib import Path


def norm(word: str) -> str:
    return " ".join(word.lower().split()).strip(" .,!?;:\"'")


class KnownWords:
    def __init__(self, path: Path):
        self.path = path
        try:
            self.words = {norm(w) for w in json.loads(path.read_text(encoding="utf-8"))}
        except (OSError, ValueError):
            self.words = set()

    def has(self, item: dict) -> bool:
        return norm(item["base"]) in self.words or norm(item["word"]) in self.words

    def toggle(self, item: dict):
        if self.has(item):
            self.words -= {norm(item["base"]), norm(item["word"])}
        else:
            self.words.add(norm(item["base"]))
        self.save()

    def replace(self, lines):
        self.words = {norm(w) for w in lines} - {""}
        self.save()

    def save(self):
        self.path.write_text(json.dumps(sorted(self.words), ensure_ascii=False, indent=1), encoding="utf-8")
