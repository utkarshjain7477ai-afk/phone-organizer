"""Works out what each photo shows and sorts it, entirely on this PC.

  python subjects.py --download   fetch the recognition model (CLIP ViT-B/32, MIT licence) from Hugging Face, checked
  python subjects.py              sort new photos; anything you moved yourself stays where you put it

Without the model it still sorts by faces, screenshots and scans. Results are in subjects.json and subjects.npz.
"""
import hashlib, http.client, json, os, sys, time, urllib.request
from pathlib import Path
import numpy as np

HERE = Path(__file__).resolve().parent
MODELS, OUT, VEC, WORDS = HERE / "models", HERE / "subjects.json", HERE / "subjects.npz", HERE / "subject-words.npz"
REPO = "https://huggingface.co/Xenova/clip-vit-base-patch32/resolve/6b7c523703ae26e39be4b03774966f8571c7f523/"
FILES = {"clip-vision.onnx": ("onnx/vision_model_int8.onnx", "0ab0c1b3ace708e539633af1744d5a95247fe4e14d3e08ff197ef82a6cb9bd93", 88_648_877),
         "clip-text.onnx": ("onnx/text_model_quantized.onnx", "73baab855d406190da9faa498cfedf65f15cf309f4cc7385b7b032e6d08e5c3a", 64_504_507),
         "clip-tokenizer.json": ("tokenizer.json", "f7f3b7af117d467b58374797691a6438d3e6b9e9cef800dfd5dced7f697a90cd", 2_224_119)}  # gitleaks:allow (public SHA-256 of the file, not a secret)
# key: (name shown, what it looks like in words)
KINDS = {
    "people": ("One person", ["a portrait photo of one person", "a selfie", "a photo of a man posing", "a photo of a woman posing"]),
    "groups": ("Together", ["a group photo of friends", "a family photo", "several people posing together", "people at a party or wedding"]),
    "food": ("Food and drink", ["a photo of food on a plate", "a restaurant meal", "a drink or a cup of coffee", "a cake or dessert", "a packet or bottle of food"]),
    "animals": ("Animals", ["a photo of a dog", "a photo of a cat", "a photo of a bird or wild animal", "a pet"]),
    "nature": ("Nature and sky", ["a landscape with mountains or trees", "a photo of the sky or a sunset", "a beach or the sea", "a photo of flowers or plants", "the moon in a dark sky"]),
    "places": ("Places and streets", ["a photo of a building", "a city street", "a temple or monument", "a view over a city at night"]),
    "rooms": ("Rooms and interiors", ["the inside of a room with furniture", "an office interior", "a hallway or a door", "a floor plan of a flat", "a construction site or unfinished room"]),
    "shops": ("Shops and shelves", ["supermarket shelves full of products", "a shop interior", "a shop front with a sign", "fridges with drinks in a store", "crates of fruit and vegetables in a shop"]),
    "vehicles": ("Cars and bikes", ["a photo of a car", "a photo of a motorcycle", "the dashboard of a car", "traffic on a road"]),
    "things": ("Things and products", ["a product photo of an object", "clothes or fabric on display", "shoes or a watch", "an electronic device on a table"]),
    "papers": ("Papers and receipts", ["a photo of a paper document", "a receipt or an invoice", "a printed till receipt with a list of items", "an identity card", "handwritten notes on paper"]),
    "screens": ("Screens and chats", ["a screenshot of a phone app", "a screenshot of a chat conversation", "a photo of a computer screen", "a spreadsheet or a website", "a payment successful screen", "a QR code"]),
    "posters": ("Posters and greetings", ["a poster with text", "a festival greeting card with text", "an advertisement or brochure", "a meme with a caption"]),
    "other": ("Everything else", ["a blurry photo", "a plain dark picture"]),
}


PIECE = 4_000_000


def piece(job):
    """One part of a file, kept on disk, so a poor connection never starts over."""
    url, at, path = job
    for tries in range(12):
        if path.exists():
            return True
        try:
            ask = urllib.request.Request(url, headers={"Range": f"bytes={at}-{at + PIECE - 1}"})
            with urllib.request.urlopen(ask, timeout=30) as r:
                data = r.read()
                whole = int(r.headers["Content-Range"].split("/")[1])
            if len(data) == min(PIECE, whole - at):
                tmp = path.with_suffix(".tmp")
                tmp.write_bytes(data)
                os.replace(tmp, path)
                return True
        except (OSError, http.client.HTTPException, TypeError):
            pass
        time.sleep(min(10, 1 + tries))
    return False


def download():
    from concurrent.futures import ThreadPoolExecutor
    MODELS.mkdir(exist_ok=True)
    for name, (src, sha, size) in FILES.items():
        if (MODELS / name).exists():
            continue
        parts = [(REPO + src, at, MODELS / f"{name}.{at // PIECE:03}.part") for at in range(0, size, PIECE)]
        with ThreadPoolExecutor(4) as ex:
            ok = list(ex.map(piece, parts))
        if not all(ok):
            sys.exit(f"{name}: {sum(ok)} of {len(ok)} pieces arrived. Run this again to fetch the rest.")
        data = b"".join(p.read_bytes() for _, _, p in parts)
        for _, _, p in parts:
            p.unlink()
        if hashlib.sha256(data).hexdigest() != sha:
            sys.exit(f"{name} does not match the published fingerprint, so it was not saved.")
        (MODELS / name).write_bytes(data)
        print(f"{name}: {len(data) / 1e6:.0f} MB, fingerprint matches", flush=True)


def words():
    """One direction per kind. Made once, so the text half of the model is not needed again."""
    sig = json.dumps(KINDS, sort_keys=True)
    if WORDS.exists():
        with np.load(WORDS) as z:
            if str(z["sig"]) == sig:
                return z["vec"], z["kind"]
    import onnxruntime as ort
    from clip_words import Tokens
    tok, run = Tokens(MODELS / "clip-tokenizer.json"), ort.InferenceSession(str(MODELS / "clip-text.onnx"), providers=["CPUExecutionProvider"])
    vec, kind = [], []
    for n, (_, lines) in enumerate(KINDS.values()):
        for line in lines:
            v = run.run(["text_embeds"], {"input_ids": np.array([tok(line)], "int64")})[0][0]
            vec.append(v / np.linalg.norm(v)), kind.append(n)
    np.savez(WORDS, vec=np.array(vec, "float32"), kind=np.array(kind), sig=np.array(sig))
    return words()


def look(ids):
    """Describes each picture as a direction, from its thumbnail."""
    import onnxruntime as ort
    from concurrent.futures import ThreadPoolExecutor
    from PIL import Image
    o = ort.SessionOptions()
    o.intra_op_num_threads = max(2, (os.cpu_count() or 4) - 4)
    run = ort.InferenceSession(str(MODELS / "clip-vision.onnx"), o, providers=["CPUExecutionProvider"])
    mean, std = np.array([.48145466, .4578275, .40821073], "float32"), np.array([.26862954, .26130258, .27577711], "float32")

    def load(i):
        try:
            with Image.open(HERE / "thumbs" / f"{i}.webp") as im:
                im = im.convert("RGB")
            s = 224 / min(im.size)
            im = im.resize((max(224, round(im.width * s)), max(224, round(im.height * s))), Image.BICUBIC)
            x, y = (im.width - 224) // 2, (im.height - 224) // 2
            return ((np.asarray(im.crop((x, y, x + 224, y + 224)), "float32") / 255 - mean) / std).transpose(2, 0, 1)
        except OSError:
            return None
    out = {}
    with ThreadPoolExecutor(4) as ex:
        for k in range(0, len(ids), 32):
            part = [(i, a) for i, a in zip(ids[k:k + 32], ex.map(load, ids[k:k + 32])) if a is not None]
            if part:
                v = run.run(["image_embeds"], {"pixel_values": np.stack([a for _, a in part])})[0]
                out.update({i: r for (i, _), r in zip(part, (v / np.linalg.norm(v, axis=1, keepdims=True)).astype("float32"))})
            if k % 1600 == 0:
                print(f"  {k:,} of {len(ids):,}", flush=True)
    return out


def main():
    if "--download" in sys.argv:
        return download()
    media = json.loads((HERE / "media.json").read_text(encoding="utf-8"))
    keys, faces = list(KINDS), {}
    if (HERE / "people" / "faces.npz").exists():
        with np.load(HERE / "people" / "faces.npz") as z:
            for f, q in zip(z["ids"], z["qual"]):
                if q > .25:
                    faces[str(f)[:14]] = faces.get(str(f)[:14], 0) + 1
    model, of = all((MODELS / f).exists() for f in ("clip-vision.onnx", "clip-text.onnx", "clip-tokenizer.json")), {}
    if model:
        have = {}
        if VEC.exists():
            with np.load(VEC) as z:
                have = dict(zip(map(str, z["ids"]), z["vec"]))
        todo = [m["id"] for m in media if m["id"] not in have and m["s"]]
        print(f"Looking at {len(todo):,} new pictures...", flush=True)
        if todo:
            have.update(look(todo))
            np.savez(VEC, ids=np.array(list(have)), vec=np.stack(list(have.values())))
        W, kind = words()
    for m in media:
        n = faces.get(m["id"], 0)
        k = "screens" if m["g"] == "screenshots" else "papers" if m["a"] == "CamScanner" else "groups" if n > 1 else "people" if n else "other"
        if model and m["id"] in have and m["g"] != "screenshots" and m["a"] != "CamScanner":
            s = 100 * (W @ have[m["id"]])
            p = np.exp(s - s.max())
            p /= p.sum()
            p = np.bincount(kind, p, len(keys))
            if n:                                   # a face that was really found counts for people
                p[keys.index("groups" if n > 1 else "people")] += .45
            elif m["g"] != "screenshots":
                p[:2] *= .6
            k = keys[int(p.argmax())] if p.max() > .30 else "other"
        of[m["id"]] = k
    tmp = OUT.with_suffix(".tmp")
    tmp.write_text(json.dumps({"kinds": [[k, KINDS[k][0]] for k in keys], "of": of, "model": model}, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, OUT)
    print({KINDS[k][0]: sum(v == k for v in of.values()) for k in keys})


if __name__ == "__main__":
    main()
