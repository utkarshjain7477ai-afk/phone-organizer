"""Back up an Android phone to a Windows PC, check it, sort it, and clean the phone up safely.

Usage: python phone.py <command> --dest "D:\\My phone" [options]     (python phone.py --help)

Only `delete` and `uninstall` change the phone. `delete` removes a file only when its content
matches the backup at that moment, and needs the exact file count the person approved.
"""
import argparse, collections, csv, datetime as dt, hashlib, json, os, re, shutil, subprocess, sys, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SD = os.environ.get("PHONE_ROOT", "/sdcard")          # overridden only by the self-test
GB, MB = 1024 ** 3, 1024 ** 2
IMG = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".gif", ".dng", ".bmp"}
VID = {".mp4", ".mov", ".3gp", ".mkv", ".webm", ".avi"}
RESERVED = re.compile(r"^(con|prn|aux|nul|com\d|lpt\d)(\..*)?$", re.I)
sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)


# ---------- phone connection ----------
def find_adb():
    if os.environ.get("ADB"):
        return os.environ["ADB"].split("|")
    local = os.environ.get("LOCALAPPDATA", "")
    for p in (shutil.which("adb"), rf"{local}\Android\Sdk\platform-tools\adb.exe",
              rf"{local}\Microsoft\WinGet\Links\adb.exe", r"C:\platform-tools\adb.exe"):
        if p and Path(p).exists():
            return [p]
    hits = list(Path(local, "Microsoft", "WinGet", "Packages").glob("Google.PlatformTools*/platform-tools/adb.exe"))
    return [str(hits[0])] if hits else None


ADB, SERIAL = find_adb(), None


def adb(*args, **kw):
    kw.setdefault("stdout", subprocess.PIPE)
    kw.setdefault("stderr", subprocess.STDOUT)
    return subprocess.run([*ADB, *(["-s", SERIAL] if SERIAL else []), *args], **kw)


def shell(cmd):
    return adb("shell", cmd).stdout.decode("utf-8", "replace").replace("\r\n", "\n")


def script(text):
    """Runs a longer script on the phone through stdin, so command length is never a limit."""
    out = adb("shell", "sh", input=text.encode("utf-8")).stdout
    return out.decode("utf-8", "replace").replace("\r\n", "\n").splitlines()


def q(path):
    return "'" + f"{SD}/{path}".replace("'", "'\\''") + "'"


def devices():
    out = subprocess.run([*ADB, "devices"], capture_output=True).stdout.decode("utf-8", "replace")
    return [line.split("\t") for line in out.replace("\r", "").splitlines()[1:] if "\t" in line]


def connect(want=None):
    global SERIAL
    if not ADB:
        sys.exit("ADB is not installed. See 'Before you start' in SKILL.md.")
    found = [d for d in devices() if not want or d[0] == want]
    if len(found) != 1:
        sys.exit("No phone found over USB debugging." if not found else "More than one device is connected. Unplug the others or pass --serial.")
    if found[0][1] != "device":
        sys.exit(f"The phone is connected but '{found[0][1]}'. Unlock it and tap Allow on the USB debugging prompt.")
    SERIAL = found[0][0]


def wait_phone(minutes=15):
    end, said = time.time() + minutes * 60, False
    while time.time() < end:
        if adb("get-state").stdout.decode("utf-8", "replace").strip() == "device":
            return True
        if not said:
            print("Phone disconnected. Waiting for it to come back...")
            said = True
        time.sleep(3)
    return False


# ---------- helpers ----------
class Paths:
    def __init__(self, dest):
        self.dest = Path(dest).resolve()
        self.orig, self.org, self.rep = self.dest / "Original copy", self.dest / "Organized", self.dest / "Reports"
        self.list, self.cand = self.rep / "phone-files.json", self.rep / "cleanup-candidates.json"


def long(p):
    p = str(p)
    return p if p.startswith("\\\\") or os.name != "nt" else "\\\\?\\" + p


def size_of(p):
    try:
        return os.stat(long(p)).st_size
    except OSError:
        return -1


def safe(name):
    n = re.sub(r'[<>:"\\|?*\x00-\x1f]', "_", name).rstrip(". ") or "_"
    return "_" + n if RESERVED.match(n) else n


def load(p, what):
    if not p.exists():
        sys.exit(f"{p.name} is missing. Run `{what}` first.")
    return json.loads(p.read_text(encoding="utf-8"))


def save(p, data):
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, p)


def write_csv(p, rows, head):
    with open(p, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(head)
        w.writerows(rows)


def sha(p):
    h = hashlib.sha256()
    with open(long(p), "rb") as f:
        while b := f.read(4 * MB):
            h.update(b)
    return h.hexdigest()


def phone_hashes(paths):
    found = {}
    def part(some):
        return script("\n".join(f"sha256sum {q(p)} 2>/dev/null" for p in some) + "\n")
    with ThreadPoolExecutor(4) as ex:
        for lines in ex.map(part, [paths[i:i + 25] for i in range(0, len(paths), 25)]):
            for line in lines:
                m = re.match(r"\\?([0-9a-f]{64})\s+\*?(.+)$", line)
                if m and m[2].startswith(SD + "/"):
                    found[m[2][len(SD) + 1:]] = m[1]
    return found


def verified(P, c):
    """Only files whose content on the phone and in the backup is the same right now."""
    print(f"Comparing {len(c):,} files on the phone with the backup, by content...")
    with ThreadPoolExecutor(1) as side, ThreadPoolExecutor(4) as ex:
        phone = side.submit(phone_hashes, sorted({i["path"] for i in c} | {i["keep"] for i in c if i["keep"]}))
        for i, h in zip(c, ex.map(lambda i: sha(P.orig / i["local"]) if size_of(P.orig / i["local"]) == i["size"] else None, c)):
            i["sha"] = h
        ph = phone.result()
    good = [i for i in c if i["sha"] and ph.get(i["path"]) == i["sha"] and (not i["keep"] or ph.get(i["keep"]) == i["sha"])]
    save(P.cand, good)
    write_csv(P.rep / "cleanup-candidates.csv", [(i["kind"], i["path"], i["keep"] or "", i["size"]) for i in good], ["Group", "Phone file", "Copy that stays", "Bytes"])
    print(f"Identical to the backup: {len(good):,} of {len(c):,}. Only these can be deleted.")
    group(good, lambda i: i["kind"])
    print(f"  Total {len(good):,} files, {sum(i['size'] for i in good) / GB:.2f} GB")


def table(rows):
    for name, n, size in rows:
        print(f"  {n:>7,} files  {size / GB:>8.2f} GB  {name}")


def group(entries, key, limit=25):
    c = collections.defaultdict(lambda: [0, 0])
    for e in entries:
        k = key(e)
        c[k][0] += 1
        c[k][1] += e["size"]
    table([(k, *v) for k, v in sorted(c.items(), key=lambda x: -x[1][1])[:limit]])


# ---------- commands ----------
def cmd_check(a):
    print("ADB:", ADB[0] if ADB else "not installed")
    try:
        import PIL
        print("Pillow:", PIL.__version__)
    except ImportError:
        print("Pillow: not installed (only the gallery needs it)")
    for d in "CDEFGHIJKLMNOPQRSTUVWXYZ":
        try:
            u = shutil.disk_usage(f"{d}:\\")
            print(f"Drive {d}: {u.free / GB:.1f} GB free of {u.total / GB:.1f} GB")
        except OSError:
            pass
    if not ADB:
        return
    found = devices()
    print("Phones:", ", ".join(f"{s} ({st})" for s, st in found) or "none over USB debugging")
    if len(found) == 1 and found[0][1] == "device":
        connect()
        print("Model:", shell("getprop ro.product.manufacturer; getprop ro.product.model").replace("\n", " ").strip())
        print(shell(f"df -h {SD} | tail -1").strip())


def cmd_scan(a, P):
    connect(a.serial)
    print("Listing every file on the phone...")
    # Batches of 100: one long command line silently drops files on phones with many of them.
    raw = adb("exec-out", f"cd {SD} && find . -type f -print0 2>/dev/null | xargs -0 -n 100 stat -c '%s|%Y|%n' 2>/dev/null",
              stderr=subprocess.DEVNULL).stdout.decode("utf-8", "surrogateescape").replace("\r\n", "\n")
    # A file that `tidy` moved on the phone keeps its place in the backup, so it is not copied twice.
    before = {(f["path"], f["size"]): f["local"] for f in (json.loads(P.list.read_text(encoding="utf-8")) if P.list.exists() else [])}
    files, used, odd = [], {v.lower() for v in before.values()}, 0
    for line in raw.split("\n"):
        m = re.match(r"(\d+)\|(-?\d+)\|\./(.+)$", line)
        if not m:
            odd += bool(line.strip())
            continue
        rel = m[3]
        if (rel, int(m[1])) in before:
            files.append({"path": rel, "local": before[rel, int(m[1])], "size": int(m[1]), "time": int(m[2])})
            continue
        parts = [safe(x) for x in rel.split("/")]
        local, n = "\\".join(parts), 2
        while local.lower() in used:
            stem, ext = os.path.splitext(parts[-1])
            local = "\\".join([*parts[:-1], f"{stem} ({n}){ext}"])
            n += 1
        used.add(local.lower())
        files.append({"path": rel, "local": local, "size": int(m[1]), "time": int(m[2])})
    count = int(shell(f"cd {SD}; find . -type f 2>/dev/null | wc -l").strip() or 0)
    gap = abs(count - len(files))
    if not files or odd or gap > max(20, count * .002):
        sys.exit(f"The list does not match the phone: listed {len(files)}, phone reports {count}, unreadable lines {odd}. Do not continue; investigate first.")
    chosen = [f for f in files if a.app_data or not f["path"].startswith(("Android/data/", "Android/obb/"))]
    save(P.list, chosen)
    left = len(files) - len(chosen)
    print(f"Listed {len(files):,} files; the phone reports {count:,}.")
    if left:
        print(f"Left out {left:,} app data files, {(sum(f['size'] for f in files) - sum(f['size'] for f in chosen)) / GB:.1f} GB (add --app-data to include them).")
    need = sum(f["size"] for f in chosen)
    P.dest.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(P.dest).free
    print(f"To copy: {len(chosen):,} files, {need / GB:.1f} GB. Free here: {free / GB:.1f} GB. {'It fits.' if free > need + 5 * GB else 'NOT ENOUGH ROOM with 5 GB to spare.'}")
    group(chosen, lambda f: "/".join(f["path"].split("/")[:3 if f["path"].startswith("Android/") else 2][:-1] or ["(loose files)"]))


def pending(P, files):
    return [f for f in files if size_of(P.orig / f["local"]) != f["size"]]


def cmd_copy(a, P):
    connect(a.serial)
    files = load(P.list, "scan")
    if shutil.disk_usage(P.dest).free < sum(f["size"] for f in pending(P, files)) + 2 * GB:
        sys.exit("Not enough room on this drive for what is left to copy.")
    lost = False
    for attempt in range(1, 5):
        todo = pending(P, files)
        print(f"Pass {attempt}: {len(todo):,} files, {sum(f['size'] for f in todo) / GB:.2f} GB to copy")
        if not todo or lost:
            break
        dirs = collections.defaultdict(list)
        for f in todo:
            dirs[os.path.dirname(f["local"])].append(f)
        for d in sorted(dirs, key=lambda d: (d.startswith("Android\\data"), d.startswith("Android\\."), d)):
            target = P.orig / d
            os.makedirs(long(target), exist_ok=True)
            plain = [f for f in dirs[d] if os.path.basename(f["local"]) == f["path"].split("/")[-1].rstrip(". ")]
            jobs = [(plain[i:i + 40], str(target)) for i in range(0, len(plain), 40)]
            jobs += [([f], str(P.orig / f["local"])) for f in dirs[d] if f not in plain]
            for chunk, to in jobs:
                if not wait_phone():
                    lost = True
                    break
                adb("pull", "-a", *[f"{SD}/{f['path']}" for f in chunk], to)
            if lost:
                break
    cmd_verify(a, P)
    if lost:
        print("The phone did not come back within 15 minutes. Plug it in and run copy again; it continues where it stopped.")


def cmd_verify(a, P):
    files = load(P.list, "scan")
    left = pending(P, files)
    print(f"RESULT: {len(files) - len(left):,} of {len(files):,} files copied with matching sizes; {len(left):,} not copied")
    if left:
        write_csv(P.rep / "not-copied.csv", [(f["path"], f["size"]) for f in left], ["Phone file", "Bytes"])
        group(left, lambda f: "/".join(f["path"].split("/")[:3]), 12)
        for f in left[:5]:
            print("   e.g.", f["path"])
    return not left


def cmd_progress(a, P):
    files = load(P.list, "scan")
    total, seen = sum(f["size"] for f in files), collections.deque(maxlen=12)
    while True:
        done = n = 0
        for f in files:
            s = size_of(P.orig / f["local"])
            if s >= 0:
                done += min(s, f["size"])
                n += s == f["size"]
        seen.append((time.time(), done))
        rate = (done - seen[0][1]) / max(1, time.time() - seen[0][0])
        eta = f"about {(total - done) / rate / 60:.0f} min left" if rate > 50000 else "estimating"
        fill = int(30 * done / max(1, total))
        print(f"\r[{'#' * fill}{'-' * (30 - fill)}] {100 * done / max(1, total):5.1f}%  {done / GB:.1f}/{total / GB:.1f} GB  {n:,}/{len(files):,} files  {eta}      ", end="", flush=True)
        if n == len(files) or a.once:
            print()
            return
        time.sleep(5)


def when(name, mtime):
    m = re.search(r"(?<!\d)((?:19|20)\d\d)[-_]?(0[1-9]|1[0-2])[-_]?(0[1-9]|[12]\d|3[01])(?!\d{3,5}(?!\d))", name)
    if not m and (s := re.search(r"_(\d\d)(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])_\d{6}", name)):
        m = ("", "20" + s[1], s[2], s[3])
    try:
        d = dt.datetime(int(m[1]), int(m[2]), int(m[3])) if m else None
        if d and d < dt.datetime.now() + dt.timedelta(days=2):
            return d
    except ValueError:
        pass
    return dt.datetime.fromtimestamp(max(0, mtime))


def real_ext(p):
    with open(long(p), "rb") as f:
        b = f.read(12)
    return (".pdf" if b[:4] == b"%PDF" else ".jpg" if b[:2] == b"\xff\xd8" else ".png" if b[1:4] == b"PNG"
            else ".mp4" if b[4:8] == b"ftyp" else "")


def sort_place(local, ext, d):
    """Where a file goes in Organized, and how strongly it is preferred when an identical copy exists."""
    x, y, ym = local.split("\\"), f"{d:%Y}", f"{d:%Y-%m}"
    low, i, v = local.lower(), ext in IMG, ext in VID
    if m := re.match(r"(?:android\\media\\com\.whatsapp(\.w4b)?\\)?whatsapp( business)?\\media\\([^\\]+)", low):
        kind = re.sub(r"^whatsapp (business )?", "", m[3]).capitalize()
        return f"WhatsApp\\{'WhatsApp Business' if m[1] or m[2] else 'WhatsApp'}\\{kind}\\{y}", 8
    if low.startswith("android\\"):
        return (f"Documents and files\\App files\\{safe(x[2])}", 7) if len(x) > 3 and x[1].lower() in ("media", "data") and (i or v or ext in {".pdf", ".m4a", ".mp3", ".wav"}) and "\\cache\\" not in low else (None, 0)
    if re.search(r"(^|\\)(call|callrecord(ing)?s?|call recordings?|call_rec)\\", low):
        return f"Call recordings\\{ym}", 1
    if "screenshot" in low and i:
        return f"Screenshots\\{ym}", 2
    if "instagram" in low:
        return f"Instagram\\{y}", 3
    if re.search(r"(^|\\)dcim\\(camera|\d{3}[a-z_]+)\\", low):
        return f"{'Videos' if v else 'Photos'}\\{y}\\{ym}", 1 if low.startswith("dcim") else 2
    if ext in (".apk", ".apks", ".xapk"):
        return "App installers", 6
    if x[0].lower() == "dcim" and len(x) > 2:
        return f"Albums and scans\\{x[1]}", 3
    if v:
        return f"Videos\\Other\\{y}", 4
    if i and x[0].lower() in ("pictures", "dcim"):
        return f"Pictures from apps\\{y}", 4
    return "Documents and files\\" + ("\\".join(x[:2]) if len(x) > 2 else x[0] if len(x) == 2 else "Loose files"), 4


def cmd_organize(a, P):
    files = load(P.list, "scan")
    if P.org.exists():
        sys.exit("Organized already exists. Rename it first if you want to sort again.")
    items = []
    for f in files:
        if not f["size"] or re.search(r"(^|\\)\.", f["local"]) or size_of(P.orig / f["local"]) != f["size"]:
            continue
        name = f["local"].split("\\")[-1]
        ext, add = os.path.splitext(name)[1].lower(), ""
        if len(ext) < 2:
            ext = add = real_ext(P.orig / f["local"])
        to, pri = sort_place(f["local"], ext, when(name, f["time"]))
        if to:
            items.append({**f, "to": to, "name": name + add, "pri": pri})
    sizes = collections.Counter(i["size"] for i in items)
    twins = [i for i in items if sizes[i["size"]] > 1]
    with ThreadPoolExecutor(4) as ex:
        for i, h in zip(twins, ex.map(lambda i: sha(P.orig / i["local"]), twins)):
            i["sha"] = h
    groups = collections.defaultdict(list)
    for i in items:
        groups[i.get("sha") or i["path"]].append(i)
    index, dups, used = [], [], set()
    for g in groups.values():
        g.sort(key=lambda i: (i["pri"], i["path"]))
        k = g[0]
        dups += [{"path": o["path"], "local": o["local"], "size": o["size"], "sha": o["sha"], "keep": k["path"]} for o in g[1:]]
        stem, ext = os.path.splitext(k["name"])
        rel, n = f"{k['to']}\\{k['name']}", 2
        while rel.lower() in used:
            rel = f"{k['to']}\\{stem} ({n}){ext}"
            n += 1
        used.add(rel.lower())
        os.makedirs(long(P.org / k["to"]), exist_ok=True)
        try:
            os.link(long(P.orig / k["local"]), long(P.org / rel))
        except OSError as e:
            sys.exit(f"Could not link {rel}: {e}. The drive must be NTFS.")
        index.append({"path": rel, "original": k["path"], "size": k["size"]})
    save(P.rep / "duplicates.json", dups)
    write_csv(P.rep / "organized-index.csv", [(i["path"], i["original"], i["size"]) for i in index], ["Organized", "Phone file", "Bytes"])
    write_csv(P.rep / "exact-duplicates.csv", [(d["path"], d["keep"], d["size"]) for d in dups], ["Duplicate", "Same as", "Bytes"])
    print(f"Sorted {len(index):,} files; {len(dups):,} exact duplicates, {sum(d['size'] for d in dups) / GB:.2f} GB")
    group(index, lambda i: i["path"].split("\\")[0])


def cmd_candidates(a, P):
    connect(a.serial)
    files, dups = load(P.list, "scan"), load(P.rep / "duplicates.json", "organize")
    c = []
    for f in files:
        low = f["path"].lower()
        kind = ("trash" if re.search(r"(^|/)(\.trash|\.trashed-[^/]*|\.recycle|\.recyclebin)(/|$)", low)
                else "installers" if low.startswith("download/") and low.endswith((".apk", ".apks", ".xapk")) else None)
        if kind and f["size"]:
            c.append({**f, "kind": kind, "keep": None})
    st = P.dest / "Gallery" / "state.json"
    if st.exists():        # photos the person removed in the gallery's Duplicates view
        with open(P.rep / "organized-index.csv", encoding="utf-8-sig", newline="") as f:
            source = {row[0]: row[1].replace("/", "\\") for row in list(csv.reader(f))[1:]}
        off = json.loads(st.read_text(encoding="utf-8"))["removed"]
        shown = {m["id"]: source.get(m["p"]) for m in json.loads((P.dest / "Gallery" / "media.json").read_text(encoding="utf-8"))}
        here, gone = {f["local"] for f in files}, set()
        for s in json.loads((P.dest / "Gallery" / "similar.json").read_text(encoding="utf-8")):
            # Only when a photo from the same set stays on the phone, so it never loses its last copy.
            if any(i not in off and shown.get(i) in here for i in s["ids"]):
                gone |= {shown[i] for i in s["ids"] if i in off and shown.get(i)}
        c += [{**f, "kind": "removed", "keep": None} for f in files if f["local"] in gone]
    c += [{**d, "kind": "whatsapp"} for d in dups if d["size"] >= MB and "whatsapp" in d["path"].lower()]
    verified(P, c)
    print("\nLarger things to decide on together:")
    big = [f for f in files if os.path.splitext(f["path"])[1].lower() in VID and f["size"] >= 200 * MB]
    calls = [f for f in files if (sort_place(f["local"], os.path.splitext(f["local"])[1].lower(), when(f["path"], f["time"]))[0] or "").startswith("Call recordings")]
    table([("videos of 200 MB or more", len(big), sum(f["size"] for f in big)), ("call recordings", len(calls), sum(f["size"] for f in calls))])


def cmd_clear(a, P):
    """Lists older media that could leave the phone. Documents, WhatsApp and anything unrecognised always stay."""
    connect(a.serial)
    day, rec = dt.datetime.fromisoformat(a.before), dt.datetime.fromisoformat(a.recordings_before or a.before)
    c = []
    for f in load(P.list, "scan"):
        low, ext = f["path"].lower(), os.path.splitext(f["path"])[1].lower()
        if not f["size"] or re.search(r"(^|/)\.", low) or low.startswith("android/"):
            continue
        d, v, i, kind = when(f["path"].split("/")[-1], f["time"]), ext in VID, ext in IMG, None
        if any(low.startswith(x.lower().strip("/") + "/") for x in a.folder):
            kind = "folder"
        elif (sort_place(f["local"], ext, d)[0] or "").startswith("Call recordings"):
            kind = "recordings" if d < rec else None
        elif d >= day or not (v or i):
            continue
        elif re.match(r"dcim/(camera|\d{3}[a-z_]+)/", low):
            kind = "videos" if v else "photos"
        elif "screenshot" in low:
            kind = "screenshots"
        elif low.startswith(("pictures/instagram/", "movies/instagram/")):
            kind = "instagram"
        if kind:
            c.append({**f, "kind": kind, "keep": None})
    verified(P, c)


def cmd_tidy(a, P):
    """Sorts camera media and call recordings into dated folders on the phone. Moves only; --undo puts everything back."""
    log = P.rep / "phone-moves.json"
    files = load(P.list, "scan")
    done = json.loads(log.read_text(encoding="utf-8")) if log.exists() else []
    if a.undo:
        moves = [{"from": m["to"], "to": m["from"]} for m in reversed(done)]
    else:
        day, rec = dt.datetime.fromisoformat(a.before), dt.datetime.fromisoformat(a.recordings_before or a.before)
        extra, g = set(), P.dest / "Gallery"
        if (g / "similar.json").exists():
            with open(P.rep / "organized-index.csv", encoding="utf-8-sig", newline="") as f:
                source = {row[0]: row[1].replace("/", "\\") for row in list(csv.reader(f))[1:]}
            shown = {m["id"]: source.get(m["p"]) for m in json.loads((g / "media.json").read_text(encoding="utf-8")) if m["g"] == "camera"}
            for s in json.loads((g / "similar.json").read_text(encoding="utf-8")):
                if s["ids"][0] in shown:
                    extra |= {shown[i] for i in s["ids"][1:] if shown.get(i)}
        taken, moves = {f["path"].lower() for f in files}, []
        for f in files:
            name, low = f["path"].split("/")[-1], f["path"].lower()
            ext, d, to = os.path.splitext(name)[1].lower(), when(name, f["time"]), None
            if re.match(r"(sdcardbackup/)?dcim/(camera|\d{3}[a-z_]+)/[^/]+$", low) and ext in IMG | VID:
                if f["local"] in extra:
                    to = "DCIM/Duplicates to check"
                elif ext in VID and f["size"] >= 200 * MB:
                    to = "DCIM/Big videos"
                elif d < day:
                    to = f"DCIM/{'Videos' if ext in VID else 'Photos'} {d:%Y}"
            elif re.match(r"recordings/call/[^/]+$", low) and d < rec:
                to = f"Recordings/Calls {d:%Y-%m}"
            if to:
                (stem, e), new, n = os.path.splitext(name), f"{to}/{name}", 2
                while new.lower() in taken:
                    new = f"{to}/{stem} ({n}){e}"
                    n += 1
                taken.add(new.lower())
                moves.append({"from": f["path"], "to": new, "size": f["size"]})
    size = {f["path"]: f["size"] for f in files}
    group([{"size": size.get(m["from"], 0), "to": m["to"]} for m in moves], lambda m: os.path.dirname(m["to"]), 40)
    if not a.apply:
        print(f"Plan only: {len(moves):,} files would move. Add --apply to do it.")
        return
    connect(a.serial)
    save(P.rep / "phone-moves-plan.json", moves)
    ok, where = [], {f["path"]: f for f in files}
    for i in range(0, len(moves), 200):
        if not wait_phone():
            break
        part = moves[i:i + 200]
        lines = [f"mkdir -p {q(d)}" for d in sorted({os.path.dirname(m["to"]) for m in part})]
        lines += [f"[ -e {q(m['from'])} ] && [ ! -e {q(m['to'])} ] && mv {q(m['from'])} {q(m['to'])} && echo MOVED {n}" for n, m in enumerate(part)]
        # Ask again what is really there, in case the cable dropped mid-way.
        script("\n".join(lines) + "\n")
        wait_phone()
        for line in script("\n".join(f"[ -e {q(m['to'])} ] && [ ! -e {q(m['from'])} ] && echo THERE {n}" for n, m in enumerate(part)) + "\n"):
            if x := re.match(r"THERE (\d+)$", line):
                m = part[int(x[1])]
                ok.append(m)
                if m["from"] in where:
                    where[m["from"]]["path"] = m["to"]
        back = {m["to"] for m in ok}
        save(log, [m for m in done if m["from"] not in back] if a.undo else done + ok)
        save(P.list, files)
    print(f"Moved {len(ok):,} of {len(moves):,} files on the phone.")


def cmd_delete(a, P):
    connect(a.serial)
    kinds = a.groups.split(",")
    c = [i for i in load(P.cand, "candidates") if i["kind"] in kinds]
    if len(c) != a.expect:
        sys.exit(f"Stopped: the person approved {a.expect} files but the list has {len(c)}. Show them the new list and ask again.")
    going = {i["path"] for i in c}
    ok = [i for i in c if i["keep"] not in going and size_of(P.orig / i["local"]) == i["size"] and sha(P.orig / i["local"]) == i["sha"]]
    lines = ['chk() { [ "$(sha256sum < "$1" 2>/dev/null | cut -c1-64)" = "$2" ]; }']
    for i in ok:
        first = f"chk {q(i['keep'])} {i['sha']} && " if i["keep"] else ""
        lines.append(f"if {first}chk {q(i['path'])} {i['sha']}; then rm -f {q(i['path'])}; [ -e {q(i['path'])} ] && echo FAILED {q(i['path'])} || echo DELETED; else echo SKIPPED {q(i['path'])}; fi")
    lines += [f"[ -e {q(k)} ] || echo KEPT-COPY-MISSING {q(k)}" for k in sorted({i["keep"] for i in ok if i["keep"]})] + ["echo FINISHED"]
    out = script("\n".join(lines) + "\n")
    (P.rep / f"cleanup-{dt.datetime.now():%Y%m%d-%H%M%S}.txt").write_text("\n".join(out), encoding="utf-8")
    n = collections.Counter(line.split(" ")[0] for line in out)
    print(f"Deleted {n['DELETED']}; skipped {n['SKIPPED'] + len(c) - len(ok)}; failed {n['FAILED']}; kept copies missing {n['KEPT-COPY-MISSING']}; finished {bool(n['FINISHED'])}")
    print(shell(f"df -h {SD} | tail -1").strip())


def cmd_apps(a, P=None):
    connect(a.serial)
    d = shell("dumpsys diskstats")
    get = lambda k: json.loads(m[1]) if (m := re.search(rf"^{k}: (\[.*\])\s*$", d, re.M)) else []
    size = {p: (x + y + z, z) for p, x, y, z in zip(get("Package Names"), get("App Sizes"), get("App Data Sizes"), get("Cache Sizes"))}
    last = {}
    for m in re.finditer(r'package=(\S+).*?lastTimeUsed="([\d-]+) [^"]*"', shell("dumpsys usagestats")):
        last[m[1]] = max(last.get(m[1], ""), m[2])
    apps = [line[8:].strip() for line in shell("pm list packages -3").splitlines() if line.startswith("package:")]
    print(f"{len(apps)} apps. Size includes data and cache. A blank or 1970 date means Android has no record, not that the app is unused.")
    for p in sorted(apps, key=lambda p: -size.get(p, (0, 0))[0]):
        t, c = size.get(p, (0, 0))
        print(f"  {t / MB:>7.0f} MB  cache {c / MB:>5.0f} MB  {last.get(p, ''):<10}  {p}")


def cmd_uninstall(a, P=None):
    connect(a.serial)
    have = {line[8:].strip() for line in shell("pm list packages -3").splitlines() if line.startswith("package:")}
    for p in a.packages:
        if p not in have or not re.fullmatch(r"[\w.]+", p):
            print(f"{p}: not an app the person installed; skipped")
            continue
        print(f"{p}: {adb('uninstall', p).stdout.decode('utf-8', 'replace').strip()}")


def cmd_gallery(a, P):
    here, g = Path(__file__).resolve().parent / "gallery", P.dest / "Gallery"
    if not P.org.exists():
        sys.exit("Run organize first.")
    g.mkdir(exist_ok=True)
    for n in ("build_index.py", "similar.py", "people.py", "subjects.py", "clip_words.py", "server.py", "index.html"):
        shutil.copyfile(here / n, g / n)
    subprocess.run([sys.executable, str(g / "build_index.py")], check=True, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    subprocess.run([sys.executable, str(g / "similar.py")], check=True, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    if a.no_shortcut:
        return
    exe = Path(sys.executable).with_name("pythonw.exe")
    env = {**os.environ, "G_EXE": str(exe if exe.exists() else sys.executable), "G_ARG": f'"{g / "server.py"}"', "G_DIR": str(g)}
    subprocess.run(["powershell", "-NoProfile", "-Command",
                    "$p=Join-Path ([Environment]::GetFolderPath('Desktop')) 'Photo gallery.lnk'; $l=(New-Object -ComObject WScript.Shell).CreateShortcut($p);"
                    "$l.TargetPath=$env:G_EXE; $l.Arguments=$env:G_ARG; $l.WorkingDirectory=$env:G_DIR; $l.IconLocation='imageres.dll,67'; $l.Save(); \"Shortcut: $p\""], check=True, env=env)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    s = p.add_subparsers(dest="cmd", required=True)
    for name, text in (("check", "tools, drives and phone"), ("scan", "list every file on the phone"), ("copy", "copy, resume and verify"),
                       ("verify", "check the copy again"), ("progress", "live progress bar"), ("organize", "sort the copy and find duplicates"),
                       ("candidates", "find what is safe to delete from the phone"), ("clear", "find older media that could leave the phone"), ("tidy", "sort the phone itself into dated folders"), ("delete", "delete approved groups from the phone"),
                       ("apps", "list apps by size and last use"), ("uninstall", "remove the named apps"), ("gallery", "build the photo gallery")):
        c = s.add_parser(name, help=text)
        c.add_argument("--serial")
        if name not in ("check", "apps", "uninstall"):
            c.add_argument("--dest", required=True)
        if name == "scan":
            c.add_argument("--app-data", action="store_true")
        if name == "progress":
            c.add_argument("--once", action="store_true")
        if name == "clear":
            c.add_argument("--before", required=True, help="YYYY-MM-DD: older camera media, screenshots and Instagram saves")
            c.add_argument("--recordings-before", help="YYYY-MM-DD for call recordings; the same date if left out")
            c.add_argument("--folder", action="append", default=[], help="a whole phone folder to include; repeatable")
        if name == "tidy":
            c.add_argument("--before", default=f"{dt.date.today() - dt.timedelta(days=90)}", help="YYYY-MM-DD: newer media stays in Camera")
            c.add_argument("--recordings-before", help="YYYY-MM-DD for call recordings")
            c.add_argument("--apply", action="store_true")
            c.add_argument("--undo", action="store_true")
        if name == "delete":
            c.add_argument("--groups", required=True, help="comma separated, as named by candidates or clear")
            c.add_argument("--expect", type=int, required=True, help="the number of files the person approved")
        if name == "uninstall":
            c.add_argument("packages", nargs="+")
        if name == "gallery":
            c.add_argument("--no-shortcut", action="store_true")
    a = p.parse_args()
    f = globals()["cmd_" + a.cmd]
    f(a) if a.cmd in ("check", "apps", "uninstall") else f(a, Paths(a.dest))


if __name__ == "__main__":
    main()
