"""Finds photos that are the same picture saved twice, and near-identical shots taken moments apart.

Writes similar.json for the gallery's Duplicates view. Works from the thumbnails and changes no photos.
In each group the first id is the suggested one to keep.
"""
import datetime as dt, json, os
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from PIL import Image, ImageChops, ImageFilter, ImageStat

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent / "Organized"


def look(m):
    """A 256-bit outline of the picture, a tiny colour copy, and how sharp and how detailed it is."""
    with Image.open(HERE / "thumbs" / f"{m['id']}.webp") as im:
        im = im.convert("RGB")
        g = im.convert("L")
        px = g.resize((17, 16), Image.BOX).tobytes()
        bits = 0
        for y in range(16):
            for x in range(16):
                bits = bits << 1 | (px[y * 17 + x] > px[y * 17 + x + 1])
        edges = ImageStat.Stat(g.filter(ImageFilter.FIND_EDGES).crop((2, 2, g.width - 2, g.height - 2))).var[0]
        return m["id"], bits, im.resize((32, 32), Image.BOX).tobytes(), edges, ImageStat.Stat(g).stddev[0]


def apart(a, b):
    d = ImageChops.difference(Image.frombytes("RGB", (32, 32), a), Image.frombytes("RGB", (32, 32), b))
    return sum(ImageStat.Stat(d).mean) / 3


def find(items, looks):
    size = {m["id"]: (ROOT / m["p"]).stat().st_size for m in items if (ROOT / m["p"]).exists()}
    items = [m for m in items if m["id"] in size and m["id"] in looks and looks[m["id"]][3] > 12]
    pic, ratio = {m["id"]: looks[m["id"]] for m in items}, {m["id"]: m["w"] / m["h"] for m in items}
    by = {m["id"]: m for m in items}
    order = sorted(items, key=lambda m: (-m["w"] * m["h"], m["g"] != "camera", -size[m["id"]], m["p"]))
    out, taken, heads = [], set(), []
    # Same picture: outline and colours both match, whatever the size or date.
    same = {}
    for m in order:
        i, bits = m["id"], pic[m["id"]][0]
        for h, hb in heads:
            if (bits ^ hb).bit_count() <= 14 and abs(ratio[i] / ratio[h] - 1) < .03 and apart(pic[i][1], pic[h][1]) < 5:
                same.setdefault(h, []).append(i)
                taken.add(i)
                break
        else:
            heads.append((i, bits))
    for h, rest in same.items():
        out.append({"kind": "same", "ids": [h, *rest]})
        taken.add(h)
    # Near-identical shots: camera photos within 20 seconds of each other.
    cam = sorted((m for m in items if m["g"] == "camera" and m["id"] not in taken), key=lambda m: m["t"])
    run, clock = [], lambda m: dt.datetime.fromisoformat(m["t"])
    def close():
        if len(run) > 1:
            best = max(run, key=lambda m: (pic[m["id"]][2], size[m["id"]]))
            out.append({"kind": "shots", "ids": [best["id"], *(m["id"] for m in run if m is not best)]})
    for m in cam:
        a = run[0] if run else None
        if a and (clock(m) - clock(run[-1])).total_seconds() <= 20 and abs(ratio[m["id"]] / ratio[a["id"]] - 1) < .03 \
                and (pic[m["id"]][0] ^ pic[a["id"]][0]).bit_count() <= 52 and apart(pic[m["id"]][1], pic[a["id"]][1]) < 14:
            run.append(m)
        else:
            close()
            run = [m]
    close()
    for g in out:
        g["bytes"] = sum(size[i] for i in g["ids"][1:])
    return sorted(out, key=lambda g: (g["kind"] != "same", -g["bytes"])), by


def main():
    items = [m for m in json.loads((HERE / "media.json").read_text(encoding="utf-8")) if not m["v"] and m["s"]]
    with ProcessPoolExecutor(max(2, (os.cpu_count() or 4) - 4)) as ex:
        looks = {i: rest for i, *rest in ex.map(look, items, chunksize=32)}
    groups, _ = find(items, looks)
    (HERE / "similar.json").write_text(json.dumps(groups, separators=(",", ":")), encoding="utf-8")
    for kind, text in (("same", "same picture saved more than once"), ("shots", "near-identical shots")):
        g = [x for x in groups if x["kind"] == kind]
        print(f"{text}: {len(g)} groups, {sum(len(x['ids']) - 1 for x in g)} extra photos, {sum(x['bytes'] for x in g) / 1073741824:.2f} GB")


if __name__ == "__main__":
    main()
