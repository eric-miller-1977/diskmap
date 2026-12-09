"""Получение, построение, сортировка и фильтрация дерева файлов."""
from .common import *

def get_items():
    out = run(f"find {pattern()} -mindepth 1 -maxdepth 1 -printf '%f\\0'")
    return sorted({n for n in out.split("\0") if n and n not in EXCLUDE})

def ensure(root, parts):
    node = root
    for part in parts:
        child = node.get(part)
        if not isinstance(child, dict):
            child = node[part] = {}
        node = child
    return node

def to_ts(s):
    """Метка времени из вывода find; пусто/мусор/отрицательное — 0.0."""
    try:
        return max(float(s), 0.0)
    except ValueError:
        return 0.0

def build_tree(names):
    root, disks, files, file_sizes = {}, {}, {}, {}
    TIMES.clear()
    for name in names:
        # NUL-разделители позволяют безопасно обрабатывать пробелы и табы в путях.
        # %T@ — время изменения, %B@ — время создания (birth time, findutils ≥ 4.9).
        out = run(f"find {pattern(name)} -printf '%y%s %T@ %B@\\0%p\\0'").split("\0")
        for kind_size, path in zip(out[0::2], out[1::2]):
            if len(kind_size) < 2 or not path:
                continue
            kind = kind_size[0]
            raw_size, _, rest = kind_size[1:].partition(" ")
            mt_s, _, bt_s = rest.partition(" ")
            try:
                size = int(raw_size)
            except ValueError:
                size = 0
            rel = path[len(MOUNT) + 1:].split("/")
            disk, parts = rel[0], tuple(rel[1:])
            if not parts:
                continue
            mt, bt = to_ts(mt_s), to_ts(bt_s)
            if bt <= 0:
                bt = mt                      # birth time неизвестен — берём mtime
            old = TIMES.get(parts)
            if old:                          # на нескольких дисках: свежий mtime, ранний btime
                mt = max(mt, old[0])
                bt = min(bt, old[1]) if old[1] > 0 and bt > 0 else max(bt, old[1])
            TIMES[parts] = (mt, bt)
            if kind == "d":
                ensure(root, parts)
            else:
                ensure(root, parts[:-1]).setdefault(parts[-1], None)
                files.setdefault(parts, set()).add(disk)
                # Одинаковый относительный файл на разных дисках учитываем один раз.
                file_sizes[parts] = max(file_sizes.get(parts, 0), size)
            disks.setdefault(parts, set()).add(disk)

    # Размер каталога — сумма размеров уникальных файлов внутри него.
    sizes = {}
    for parts, size in file_sizes.items():
        for depth in range(1, len(parts) + 1):
            parent = parts[:depth]
            sizes[parent] = sizes.get(parent, 0) + size

    # Источник файловой системы для каждого диска (findmnt — там, где диски смонтированы).
    devices = {}
    for disk in sorted({d for ds in disks.values() for d in ds}):
        out = run(f"findmnt --noheadings --raw --target {shlex.quote(f'{MOUNT}/{disk}')} "
                  "--output SOURCE 2>/dev/null").strip()
        devices[disk] = out.splitlines()[0].strip() if out else "?"

    # Каталог всегда побеждает файл с тем же именем — сообщаем о потере.
    for parts, ds in files.items():
        node = root
        for part in parts:
            node = node.get(part) if isinstance(node, dict) else None
        if isinstance(node, dict):
            NOTES.append(f"{'/'.join(parts)}: файл ({', '.join(sorted(ds))}) скрыт каталогом")
    return root, disks, sizes, devices


# ---------- сортировка ----------

def sort_items(node, path=()):
    """Элементы узла в текущем порядке; папки всегда выше файлов."""
    items = sorted(node.items(), key=lambda kv: kv[0].lower())
    if SORT["mode"] == "name":
        if SORT["rev"]:
            items.reverse()
    else:
        i = 0 if SORT["mode"] == "mtime" else 1
        # по умолчанию новые сверху; sort стабильный — равные остаются по имени
        items.sort(key=lambda kv: TIMES.get(path + (kv[0],), (0, 0))[i],
                   reverse=not SORT["rev"])
    items.sort(key=lambda kv: kv[1] is None)      # стабильно: папки вперёд
    return items

def sort_label():
    if SORT["mode"] == "name":
        d = "Я→А" if SORT["rev"] else "А→Я"
    else:
        d = "старые сверху" if SORT["rev"] else "новые сверху"
    return f"сортировка: {SORT_LABEL[SORT['mode']]} ({d})"

def fmt_date(path):
    ts = TIMES.get(path, (0, 0))[0 if SORT["mode"] == "mtime" else 1]
    return time.strftime("%Y-%m-%d", time.localtime(ts)) if ts > 0 else "—"

def all_paths(node, path=()):
    for name, child in sort_items(node, path):
        p = path + (name,)
        yield p
        if isinstance(child, dict):
            yield from all_paths(child, p)

def make_filter(matches):
    hit = set(matches)
    anc = {p[:i] for p in matches for i in range(1, len(p))}

    def ok(p):
        return p in anc or p in hit or any(p[:i] in hit for i in range(1, len(p)))

    return ok, anc

def flatten(node, expanded, ok=None, path=(), prefix="", top=True):
    rows = []
    items = [kv for kv in sort_items(node, path)
             if ok is None or ok(path + (kv[0],))]
    for i, (name, child) in enumerate(items):
        last = i == len(items) - 1
        p = path + (name,)
        conn = "" if top else ("\\__ " if last else "|__ ")
        rows.append((p, prefix + conn, name, child))
        if isinstance(child, dict) and p in expanded:
            ext_ = "" if top else ("    " if last else "|   ")
            rows += flatten(child, expanded, ok, p, prefix + ext_, False)
    return rows

def next_match(matches, pos, cur_path, step):
    if not matches:
        return None
    here = pos.get(cur_path, -1)
    if step > 0:
        for p in matches:
            if pos[p] > here:
                return p
        return matches[0]
    for p in reversed(matches):
        if pos[p] < here:
            return p
    return matches[-1]

# ---------- экраны ----------
