"""Finds faces and groups the ones that look like the same person, entirely on this PC.

  python people.py --download    fetch the two face models from OpenCV's GitHub (39 MB, checked)
  python people.py               look at new photos and update the groups; names and fixes are kept

Everything it learns is in the `people` folder next to this file. Delete that folder to forget it all.
"""
import hashlib, json, os, sys, urllib.request, uuid
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
import numpy as np

HERE = Path(__file__).resolve().parent
ROOT, OUT, MODELS = HERE.parent / "Organized", HERE / "people", HERE / "models"
BASE = "https://github.com/opencv/opencv_zoo/raw/main/models/"
FILES = {
    "face_detection_yunet_2023mar.onnx": ("face_detection_yunet/", "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"),
    "face_recognition_sface_2021dec.onnx": ("face_recognition_sface/", "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79")}
SAME = .50        # how alike two faces must be to be linked
JOIN = .62        # how alike two whole groups must be to become one
tools = None


def good(name):
    p = MODELS / name
    return p.exists() and hashlib.sha256(p.read_bytes()).hexdigest() == FILES[name][1]


def download():
    MODELS.mkdir(exist_ok=True)
    for name, (folder, sha) in FILES.items():
        if not good(name):
            data = urllib.request.urlopen(BASE + folder + name, timeout=120).read()
            if hashlib.sha256(data).hexdigest() != sha:
                sys.exit(f"{name} does not match OpenCV's published fingerprint. Not saved.")
            (MODELS / name).write_bytes(data)
        print(f"{name}: verified")


def faces_in(m):
    global tools
    import cv2
    from PIL import Image, ImageOps
    if tools is None:
        cv2.setNumThreads(1)
        cv2.utils.logging.setLogLevel(cv2.utils.logging.LOG_LEVEL_ERROR)
        d, r = (str(MODELS / n) for n in FILES)
        tools = cv2.FaceDetectorYN.create(d, "", (320, 320), .82, .3, 500), cv2.FaceRecognizerSF.create(r, "")
    found = []
    try:
        path = HERE / "converted" / f"{m['id']}.jpg"
        with Image.open(path if path.exists() else ROOT / m["p"]) as im:
            if im.format == "JPEG":
                im.draft("RGB", (1500, 1500))
            im = ImageOps.exif_transpose(im).convert("RGB")
        im.thumbnail((1400, 1400))
        a = np.asarray(im)[:, :, ::-1].copy()
        h, w = a.shape[:2]
        tools[0].setInputSize((w, h))
        _, rows = tools[0].detect(a)
        for n, f in enumerate(rows if rows is not None else []):
            x, y, fw, fh = f[:4]
            if min(fw, fh) < 44:
                continue
            v = tools[1].feature(tools[1].alignCrop(a, f)).flatten()
            s = max(fw, fh) * .8
            cx, cy = x + fw / 2, y + fh / 2
            im.crop((int(cx - s), int(cy - s), int(cx + s), int(cy + s))).resize((192, 192)).save(OUT / "faces" / f"{m['id']}{n:02d}.webp", quality=82)
            found.append((f"{m['id']}{n:02d}", float(f[14]) * min(1.0, min(fw, fh) / 160), (v / np.linalg.norm(v)).astype("float32")))
    except Exception as e:
        return m["id"], [], f"{type(e).__name__}"
    return m["id"], found, None


def cluster(V, Q):
    """Chinese whispers over the links between alike faces, then joins groups whose averages match."""
    n = len(V)
    links = []
    for i in range(0, n, 1024):
        S = V[i:i + 1024] @ V.T
        for k in range(len(S)):
            S[k, i + k] = 0
            j = np.nonzero(S[k] > SAME)[0]
            if len(j) > 60:
                j = j[np.argsort(-S[k][j])[:60]]
            links.append((j, S[k][j]))
    label, rng = np.arange(n), np.random.default_rng(1)
    for _ in range(25):
        changed = 0
        for i in rng.permutation(n):
            j, s = links[i]
            if len(j):
                u, inv = np.unique(label[j], return_inverse=True)
                new = u[np.argmax(np.bincount(inv, weights=s))]
                changed += new != label[i]
                label[i] = new
        if not changed:
            break
    groups = [list(np.nonzero(label == k)[0]) for k in np.unique(label)]
    while True:
        big = [g for g in groups if len(g) > 1]
        if len(big) < 2:
            return groups
        C = np.stack([centre(V[g], Q[g]) for g in big])
        S = C @ C.T
        np.fill_diagonal(S, 0)
        a, b = np.unravel_index(np.argmax(S), S.shape)
        if S[a, b] < JOIN:
            return groups
        big[a] += big[b]
        groups = [g for k, g in enumerate(big) if k != b] + [g for g in groups if len(g) == 1]


def centre(V, Q):
    c = (V * Q[:, None]).sum(0)
    return c / np.linalg.norm(c)


def main():
    if "--download" in sys.argv:
        return download()
    if not all(good(n) for n in FILES):
        sys.exit("The face models are missing. Run: python people.py --download")
    (OUT / "faces").mkdir(parents=True, exist_ok=True)
    st = HERE / "state.json"
    off = json.loads(st.read_text(encoding="utf-8"))["removed"] if st.exists() else {}
    media = [m for m in json.loads((HERE / "media.json").read_text(encoding="utf-8")) if not m["v"] and m["g"] != "screenshots" and m["id"] not in off]
    ids, vec, qual, seen = [], [], [], set()
    if (OUT / "faces.npz").exists():
        with np.load(OUT / "faces.npz") as z:
            ids, vec, qual, seen = list(z["ids"]), list(z["vec"]), list(z["qual"]), set(z["seen"])
    todo, bad = [m for m in media if m["id"] not in seen], 0
    print(f"Looking for faces in {len(todo):,} new photos...", flush=True)
    if todo:
        with ProcessPoolExecutor(max(2, (os.cpu_count() or 4) - 4)) as ex:
            for n, (i, found, err) in enumerate(ex.map(faces_in, todo, chunksize=8), 1):
                seen.add(i)
                bad += bool(err)
                for f, q, v in found:
                    ids.append(f), qual.append(q), vec.append(v)
                if n % 1000 == 0:
                    print(f"  {n:,} of {len(todo):,}", flush=True)
        np.savez(OUT / "faces.npz", ids=np.array(ids), vec=np.array(vec, "float32").reshape(-1, 128), qual=np.array(qual, "float32"), seen=np.array(sorted(seen)))
    live = {m["id"] for m in media}
    use = [k for k, f in enumerate(ids) if f[:14] in live]
    at, store = {ids[k]: k for k in use}, OUT / "people.json"
    V, Q = np.array(vec, "float32").reshape(-1, 128), np.array(qual, "float32")
    data = json.loads(store.read_text(encoding="utf-8")) if store.exists() else {"people": [], "loose": []}
    # Groups the person named, merged or fixed stay as they are; new faces may join them.
    fixed = [p for p in data["people"] if p.get("name") or p.get("hidden") or p.get("edited")]
    for p in fixed:
        p["faces"] = [f for f in p["faces"] if f in at]
    fixed = [p for p in fixed if p["faces"]]
    placed = {f for p in fixed for f in p["faces"]} | set(data["loose"])
    free = [k for k in use if ids[k] not in placed]
    if fixed and free:
        C = np.stack([centre(V[[at[f] for f in p["faces"]]], Q[[at[f] for f in p["faces"]]]) for p in fixed])
        S, rest = V[free] @ C.T, []
        for k, row in zip(free, S):
            b = int(np.argmax(row))
            fixed[b]["faces"].append(ids[k]) if row[b] > .60 else rest.append(k)
        free = rest
    people = fixed
    if free:
        F = np.array(free)
        people = fixed + [{"id": uuid.uuid4().hex[:12], "name": "", "faces": [ids[F[i]] for i in g]} for g in cluster(V[F], Q[F])]
    for p in people:
        p["faces"].sort(key=lambda f: -Q[at[f]])
    people.sort(key=lambda p: -len({f[:14] for f in p["faces"]}))
    tmp = store.with_suffix(".tmp")
    tmp.write_text(json.dumps({"people": people, "loose": data["loose"]}, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, store)
    n = [len({f[:14] for f in p["faces"]}) for p in people]
    print(f"{len(use):,} faces; {sum(x >= 3 for x in n)} people in 3 or more photos; biggest groups {n[:12]}; photos not readable {bad}")


if __name__ == "__main__":
    main()
