"""Turns a plain English line into the numbers the recognition model reads (CLIP byte-pair encoding, ASCII text)."""
import json, re


class Tokens:
    def __init__(self, path):
        m = json.loads(path.read_text(encoding="utf-8"))["model"]
        self.vocab = m["vocab"]
        self.rank = {tuple(x.split(" ") if isinstance(x, str) else x): i for i, x in enumerate(m["merges"])}

    def word(self, w):
        p = list(w[:-1]) + [w[-1] + "</w>"]
        while len(p) > 1:
            i = min(range(len(p) - 1), key=lambda k: self.rank.get((p[k], p[k + 1]), 1e9))
            if (p[i], p[i + 1]) not in self.rank:
                break
            p[i:i + 2] = [p[i] + p[i + 1]]
        return [self.vocab[x] for x in p]

    def __call__(self, line):
        ids = [i for w in re.findall(r"[a-z]+|[0-9]|[^\sa-z0-9]+", line.lower()) for i in self.word(w)]
        return [self.vocab["<|startoftext|>"], *ids[:75], self.vocab["<|endoftext|>"]]
