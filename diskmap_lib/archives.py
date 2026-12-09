"""Определение и безопасная распаковка архивов."""
from .common import *

TAR_FLAGS = {"gzip": "-z", "xz": "-J", "bzip2": "-j", "zstd": "--zstd"}
# zip/rar/7z читать потоком ненадёжно (нужен произвольный доступ к файлу)

FILE_KINDS = ("zip", "rar", "7z")

def extracting_now():
    return any(j["state"] == "run" for j in JOBS)

def cancel_jobs():
    """Прерывает все фоновые задачи (распаковку, передачу и удаление)."""
    n = 0
    for j in JOBS:
        if j["state"] == "run":
            j["cancel"] = True
            n += 1
            if j.get("src"):
                try:
                    j["src"].kill()          # разблокирует чтение, если ssh завис
                except OSError:
                    pass
            if j.get("proc"):
                _signal(j["proc"], signal.SIGTERM)   # unzip/unrar/7z на второй стадии
    return n

def archive_kind(remote):
    """Определяет ZIP/RAR/7z напрямую, сжатый tar — через распознавание содержимого.

    `file -z` разжимает файл перед определением типа. Для ZIP это может скрыть сигнатуру
    архива и вернуть тип вложенного текста (например, ASCII text), поэтому сначала
    обязательно проверяем обычный вывод `file -b`.
    """
    q = shlex.quote(remote)
    plain = run(f"file -b -- {q} 2>/dev/null").lower()

    if "7-zip archive" in plain:
        return "7z"
    if "rar archive" in plain:
        return "rar"
    if "zip archive" in plain or "java archive" in plain:
        return "zip"
    if "tar archive" in plain:
        return "tar"

    # Для gzip/xz/bzip2/zstd-обёрток file -b видит только компрессор.
    if any(marker in plain for marker in
           ("gzip compressed", "xz compressed", "bzip2 compressed", "zstandard compressed",
            "zstd compressed")):
        deep = run(f"file -bz -- {q} 2>/dev/null").lower()
        if "tar archive" in deep:
            # Компрессор надёжнее брать из plain: file -bz на части версий
            # отдаёт только "POSIX tar archive" без метки компрессора.
            for kind, marker in (("gzip", "gzip compressed"),
                                 ("xz", "xz compressed"),
                                 ("bzip2", "bzip2 compressed"),
                                 ("zstd", "zstandard compressed"),
                                 ("zstd", "zstd compressed")):
                if marker in plain:
                    return kind
            return "tar"
    return None

def extract_status(width):
    """Строка статуса активной фоновой задачи для футера или пустая строка."""
    active = [j for j in JOBS if j["state"] == "run"]
    if not active:
        return ""
    j = active[0]
    done, total = j["done"], j["total"]
    elapsed = max(time.monotonic() - j["t0"], 0.001)
    speed = done / elapsed
    more = f" +{len(active) - 1}" if len(active) > 1 else ""
    phase = j.get("phase")
    icon = {"get": "⬇", "unpack": "📦", "move": "🚚", "delete": "🗑"}.get(phase, "⏳")
    if phase == "unpack":                    # распаковщик прогресса не отдаёт
        frac = None
        right = f" распаковка… {fmt_time(elapsed)}{more}"
    elif phase == "delete":
        frac = min(done / total, 1.0) if total else None
        right = f" удаление {done}/{total} объектов{more}"
    elif total:
        frac = min(done / total, 1.0)
        eta = fmt_time((total - done) / speed) if speed > 0 and done else "--:--"
        right = (f" {frac * 100:3.0f}%  {human(done)}/{human(total)}  "
                 f"{human(speed)}/s  ETA {eta}{more}")
    else:
        frac = None
        right = f" {human(done)}  {human(speed)}/s{more}"
    room = width - 1
    label = f"{icon} {clean(j.get('cur') or j['name'])[:24]} "
    if room - len(label) - len(right) - 2 < 10:
        label = f"{icon} "
    if room - len(label) - len(right) - 2 < 10:
        if frac is not None:
            right = f" {frac * 100:3.0f}%"
        else:
            right = f" {fmt_time(elapsed)}" if phase == "unpack" else f" {human(done)}"
    barw = max(room - len(label) - len(right) - 2, 3)
    if frac is not None:
        fill = int(barw * frac)
        bar = "█" * fill + "░" * (barw - fill)
    else:                                    # размер неизвестен — бегущий блок
        cells = ["░"] * barw
        start_ = int(elapsed * 6) % barw
        for i in range(min(4, barw)):
            cells[(start_ + i) % barw] = "█"
        bar = "".join(cells)
    return f"{label}[{bar}]{right}"

def safe_extract_zip(archive, dest, cancelled=lambda: False):
    """Распаковывает ZIP без следования по симлинкам и без перезаписи.

    Пути из архива проверяются до записи. Каждый каталог открывается через dir_fd
    с O_NOFOLLOW, а файлы создаются эксклюзивно (O_EXCL), поэтому уже существующие
    файлы и символьные ссылки не могут перенаправить запись за пределы dest.
    Символьные ссылки и специальные типы файлов из ZIP намеренно пропускаются.
    Возвращает (извлечено, пропущено, ошибки, отменено).
    """
    root = os.path.realpath(dest)
    os.makedirs(root, exist_ok=True)
    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    file_flags = (os.O_WRONLY | os.O_CREAT | os.O_EXCL
                  | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0))
    root_fd = os.open(root, dir_flags)
    extracted = skipped = 0
    errors = []

    def open_dirs(parts):
        """Открывает/создаёт цепочку каталогов относительно уже открытого dir fd."""
        fd = os.dup(root_fd)
        try:
            for part in parts:
                try:
                    os.mkdir(part, 0o755, dir_fd=fd)
                except FileExistsError:
                    pass
                child_fd = os.open(part, dir_flags, dir_fd=fd)
                os.close(fd)
                fd = child_fd
            return fd
        except BaseException:
            os.close(fd)
            raise

    try:
        with zipfile.ZipFile(archive) as zf:
            for info in zf.infolist():
                if cancelled():
                    return extracted, skipped, errors, True

                raw = info.filename
                # ZIP использует '/' независимо от ОС. Обратный слеш, абсолютные
                # пути, drive-letter и '..' отвергаем, не пытаясь нормализовать.
                if (not raw or raw.startswith(("/", "\\")) or "\\" in raw
                        or "\x00" in raw):
                    skipped += 1
                    continue
                is_dir = info.is_dir()
                trimmed = raw[:-1] if is_dir and raw.endswith("/") else raw
                parts = trimmed.split("/")
                if (not trimmed or any(part in ("", ".", "..") for part in parts)
                        or re.match(r"^[A-Za-z]:", parts[0])):
                    skipped += 1
                    continue

                mode = (info.external_attr >> 16) & 0xFFFF
                kind = stat.S_IFMT(mode)
                if kind == stat.S_IFLNK or kind not in (0, stat.S_IFREG, stat.S_IFDIR):
                    skipped += 1
                    continue
                if kind == stat.S_IFDIR:
                    is_dir = True

                try:
                    if is_dir:
                        fd = open_dirs(parts)
                        os.close(fd)
                        continue

                    parent_fd = open_dirs(parts[:-1])
                    out_fd = None
                    try:
                        try:
                            out_fd = os.open(parts[-1], file_flags, 0o600, dir_fd=parent_fd)
                        except FileExistsError:
                            skipped += 1
                            continue
                        target = os.fdopen(out_fd, "wb")
                        out_fd = None                    # fd теперь принадлежит target
                        with target:
                            with zf.open(info, "r") as source:
                                while True:
                                    if cancelled():
                                        raise InterruptedError("распаковка отменена")
                                    chunk = source.read(1024 * 1024)
                                    if not chunk:
                                        break
                                    target.write(chunk)
                        extracted += 1
                    except InterruptedError:
                        if out_fd is not None:
                            os.close(out_fd)
                        try:
                            os.unlink(parts[-1], dir_fd=parent_fd)
                        except OSError:
                            pass
                        raise
                    except Exception as e:  # повреждённый/зашифрованный элемент
                        if out_fd is not None:
                            os.close(out_fd)
                        try:
                            os.unlink(parts[-1], dir_fd=parent_fd)
                        except OSError:
                            pass
                        errors.append(f"{raw}: {e}")
                    finally:
                        os.close(parent_fd)
                except InterruptedError:
                    return extracted, skipped, errors, True
                except OSError as e:
                    # Например, в уже существующем пути находится симлинк/файл.
                    # Элемент пропускается; по такому пути запись не выполняется.
                    skipped += 1
                    errors.append(f"{raw}: {e}")
    finally:
        os.close(root_fd)

    return extracted, skipped, errors, False

def pick_extractor(kind):
    """(функция(архив, папка) → argv, допустимые коды возврата) первого найденного
    распаковщика. Если ни одного нет — (None, подсказка)."""
    sz = next((t for t in ("7zz", "7z", "7za", "7zr") if shutil.which(t)), None)
    bsd = "bsdtar" if shutil.which("bsdtar") else None
    cands = []
    if kind == "zip" and shutil.which("unzip"):
        # -n: никогда не перезаписывать существующие файлы.
        cands.append((lambda a, d: ["unzip", "-n", "-q", a, "-d", d], (0, 1)))   # 1 = предупреждения/пропуски
    if kind == "rar":
        if shutil.which("unrar"):
            # -o-: пропускать уже существующие файлы, -y: не задавать вопросы.
            cands.append((lambda a, d: ["unrar", "x", "-y", "-idq", "-o-", a, d + "/"], (0,)))
        if shutil.which("unar"):
            # -s / --force-skip: безопасно пропустить совпадающие имена.
            cands.append((lambda a, d: ["unar", "-q", "-s", "-o", d, a], (0,)))
    if sz:
        # -aos: пропускать существующие файлы.
        cands.append((lambda a, d: [sz, "x", "-y", "-aos", f"-o{d}", a], (0,)))
    if bsd:
        # -k: сохранять существующие файлы.
        cands.append((lambda a, d: [bsd, "-k", "-xf", a, "-C", d], (0,)))
    if cands:
        return cands[0]
    need = {"zip": "unzip, 7z или bsdtar", "rar": "unrar, unar или 7z", "7z": "7z или bsdtar"}
    return None, f"для {kind} нужна программа: {need[kind]}"

def extract_via_file(remote, name, kind, dest, total):
    """zip/rar/7z: по SSH сначала докачиваем архив во временный файл в dest (там точно
    есть место), затем распаковываем и удаляем его. Две стадии в статус-баре:
    ⬇ скачивание (с процентами) и 📦 распаковка (бегущий блок)."""
    if kind == "zip":
        build, ok_rcs = None, (0,)
    else:
        build, ok_rcs = pick_extractor(kind)
        if not build:
            return ok_rcs                    # здесь — подсказка, чего не хватает
    src = out = part = None
    fd = None
    try:
        if SSH_HOST:
            pfd, part = tempfile.mkstemp(dir=dest, prefix=".diskmap-", suffix=f".{kind}")
            out = os.fdopen(pfd, "wb")
            src = subprocess.Popen(
                ["ssh", *SSH_OPTS, SSH_HOST, f"cat -- {shlex.quote(remote)}"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
            fd = src.stdout.fileno()
    except OSError as e:
        if out:
            out.close()
        if part:
            _unlink(part)
        return f"{name}: {e}"

    job = {"name": name, "done": 0, "total": total, "t0": time.monotonic(),
           "state": "run", "cancel": False, "src": src, "proc": None,
           "phase": "get" if SSH_HOST else "unpack"}
    JOBS[:] = [j for j in JOBS if j["state"] == "run"]
    JOBS.append(job)

    def finish(note):
        if part:
            _unlink(part)
        NOTES.append(note)                   # сначала сообщение, потом снимаем статус
        job["state"] = "done"

    def worker():
        archive = part or remote
        if SSH_HOST:
            fail = ""
            try:
                while not job["cancel"]:
                    chunk = os.read(fd, 65536)
                    if not chunk:
                        break
                    out.write(chunk)
                    job["done"] += len(chunk)
            except OSError as e:             # например, на диске кончилось место
                fail = str(e)
            try:
                out.close()
            except OSError as e:
                fail = fail or str(e)
            if job["cancel"] or fail:
                src.kill()
            src_rc = src.wait()
            if job["cancel"]:
                return finish(f"■ {name}: скачивание отменено")
            if fail:
                return finish(f"{name}: {fail}")
            if src_rc:
                return finish(f"{name}: ssh/cat завершился с кодом {src_rc}, архив скачан не целиком")
            job["phase"], job["done"], job["total"] = "unpack", 0, 0
            job["t0"] = time.monotonic()

        if kind == "zip":
            try:
                count, skipped, errors, was_cancelled = safe_extract_zip(
                    archive, dest, cancelled=lambda: job["cancel"])
            except Exception as e:              # noqa: BLE001 — ошибка архива/файловой системы
                return finish(f"{name}: ошибка безопасной ZIP-распаковки — {e}")
            if was_cancelled or job["cancel"]:
                finish(f"■ {name}: распаковка отменена (извлечённые файлы оставлены)")
            elif errors:
                hint = "; ".join(clean(e) for e in errors[:2])
                more = f"; …ещё {len(errors) - 2}" if len(errors) > 2 else ""
                finish(f"✔ {name}: извлечено {count}, пропущено {skipped}; ошибки: {hint}{more}")
            elif skipped:
                finish(f"✔ {name}: извлечено {count}, пропущено {skipped} (ссылки/существующие пути)")
            else:
                finish(f"✔ {name} распакован в {dest}")
            return

        errf, errpath = temp_log("log-")
        try:
            proc = subprocess.Popen(build(archive, dest), stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL, stderr=errf,
                                    start_new_session=True)
        except OSError as e:
            if errpath:
                _unlink(errpath)
            return finish(f"{name}: не удалось запустить: {e}")
        finally:
            if errf is not subprocess.DEVNULL:
                errf.close()
        job["proc"] = proc
        if job["cancel"]:                    # отмену нажали, пока процесс запускался
            _signal(proc, signal.SIGTERM)
        rc = proc.wait()
        err = _error_line(errpath, head=True) if errpath else ""
        if errpath:
            _unlink(errpath)
        if job["cancel"]:
            finish(f"■ {name}: распаковка отменена (файлы в {dest} могут быть неполными)")
        elif rc not in ok_rcs:
            finish(f"{name}: ошибка распаковки — {err or f'код {rc}'}")
        elif rc:
            finish(f"✔ {name} распакован в {dest} (есть предупреждения)")
        else:
            finish(f"✔ {name} распакован в {dest}")

    threading.Thread(target=worker, daemon=True).start()
    if SSH_HOST:
        return f"⬇ скачиваю {name} ({kind}) → {dest}"
    return f"📦 распаковываю {name} ({kind}) → {dest}"

def extract(remote, name, kind, dest, total=0):
    """Распаковка в фоне. tar: источник → (python, считает байты) → tar -x в папку dest
    на этой машине; zip/rar/7z — через extract_via_file. Прогресс — в JOBS, итог — в NOTES.
    Возвращает текст для футера."""
    dest = os.path.abspath(os.path.expanduser(dest or EXTRACT_DEFAULT))
    try:
        os.makedirs(dest, exist_ok=True)
    except OSError as e:
        return f"{dest}: {e}"
    if kind in FILE_KINDS:
        return extract_via_file(remote, name, kind, dest, total)
    # --skip-old-files продолжает распаковку, но никогда не заменяет существующие файлы.
    tar_argv = ["tar", "-x", "-f", "-", "-C", dest, "--no-same-owner", "--skip-old-files"]
    if kind in TAR_FLAGS:
        tar_argv.append(TAR_FLAGS[kind])

    src = infile = None
    try:
        if SSH_HOST:
            src = subprocess.Popen(
                ["ssh", *SSH_OPTS, SSH_HOST, f"cat -- {shlex.quote(remote)}"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
            fd = src.stdout.fileno()
        else:
            infile = open(remote, "rb", buffering=0)
            fd = infile.fileno()
    except OSError as e:
        return f"{name}: {e}"

    errf, errpath = temp_log("log-")
    try:
        tar = subprocess.Popen(tar_argv, stdin=subprocess.PIPE,
                               stdout=subprocess.DEVNULL, stderr=errf)
    except OSError as e:
        if src:
            src.kill()
            src.wait()
        if infile:
            infile.close()
        if errpath:
            _unlink(errpath)
        if isinstance(e, FileNotFoundError):
            return f"не найдена программа: {e.filename}"
        return f"не удалось запустить: {e}"
    finally:
        if errf is not subprocess.DEVNULL:
            errf.close()

    job = {"name": name, "done": 0, "total": total, "t0": time.monotonic(),
           "state": "run", "cancel": False, "src": src, "proc": tar}
    JOBS[:] = [j for j in JOBS if j["state"] == "run"]    # старые завершённые не копим
    JOBS.append(job)

    def worker():
        aborted = False
        try:
            while not job["cancel"]:
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                tar.stdin.write(chunk)
                job["done"] += len(chunk)
        except OSError:                       # tar закрылся раньше времени
            aborted = True
        try:
            tar.stdin.close()
        except OSError:
            aborted = True
        if job["cancel"]:
            tar.terminate()
        if (job["cancel"] or aborted) and src:
            src.kill()
        rc = tar.wait()
        src_rc = src.wait() if src else 0
        if infile:
            infile.close()
        err = _error_line(errpath) if errpath else ""
        if errpath:
            _unlink(errpath)
        if job["cancel"]:
            note = f"■ {name}: распаковка отменена (файлы в {dest} могут быть неполными)"
        elif rc:
            note = f"{name}: ошибка распаковки — {err or f'код {rc}'}"
        elif src_rc:
            note = f"{name}: ssh/cat завершился с кодом {src_rc}, архив мог прийти не целиком"
        else:
            note = f"✔ {name} распакован в {dest}"
        NOTES.append(note)                    # сначала сообщение, потом снимаем статус
        job["state"] = "done"

    threading.Thread(target=worker, daemon=True).start()
    return f"⏳ распаковываю {name} ({kind}) → {dest}"

# ---------- выделение и открытие ----------
