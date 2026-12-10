"""Общие функции, удалённые команды, кэш и управление процессами."""
from .config import *

def ext(name):
    return os.path.splitext(name)[1].lower().lstrip(".")

def first_disk(disks, path):
    ds = disks.get(path)
    return min(ds) if ds else None

def scroll(cur, top, view):
    """Сдвигает верхнюю строку так, чтобы курсор оставался в видимой области."""
    return min(max(top, cur - view + 1), cur)


def navigate(key, cur, n, view):
    """Новая позиция курсора для клавиш перемещения, иначе None."""
    if key in KEY_DOWN:
        return min(cur + 1, n - 1)
    if key in KEY_UP:
        return max(cur - 1, 0)
    if key == "KEY_NPAGE":
        return min(cur + view, n - 1)
    if key == "KEY_PPAGE":
        return max(cur - view, 0)
    if key == "g":
        return 0
    if key == "G":
        return n - 1
    return None

def start(argv, **kw):
    """Popen отдельной сессией. Возвращает (процесс, '') или (None, текст ошибки)."""
    try:
        return subprocess.Popen(argv, stdin=subprocess.DEVNULL,
                                start_new_session=True, **kw), ""
    except FileNotFoundError as e:
        return None, f"не найдена программа: {e.filename}"
    except OSError as e:
        return None, f"не удалось запустить: {e}"

def _unlink(p):
    try:
        os.unlink(p)
    except OSError:
        pass

# ---------- выполнение команд ----------

def run(cmd, timeout=CMD_TIMEOUT):
    """Stdout команды. RuntimeError — сбой транспорта; rc != 0 — предупреждение в NOTES."""
    if SSH_HOST:
        inner = cmd + "\n" + f"printf '{EXIT_MARK}%s\\n' \"$?\" >&2"
        argv = ["ssh", *SSH_OPTS, SSH_HOST, "sh -c " + shlex.quote(inner)]
    else:
        argv = ["sh", "-c", cmd]
    try:
        p = subprocess.run(argv, capture_output=True, stdin=subprocess.DEVNULL, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"команда не завершилась за {timeout:.0f} с")
    except OSError as e:
        raise RuntimeError(f"не удалось запустить {argv[0]}: {e}")

    out = p.stdout.decode(errors="surrogateescape")
    err = p.stderr.decode(errors="surrogateescape")
    if SSH_HOST:
        head, mark, tail = err.rpartition(EXIT_MARK)
        if not mark:                      # маркера нет — до команды дело не дошло
            raise RuntimeError(err.strip() or f"ssh вернул {p.returncode}, хост не ответил")
        err = head
        try:
            rc = int(tail.strip())
        except ValueError:
            rc = p.returncode
    else:
        rc = p.returncode
    if rc:
        first = err.strip().splitlines()
        NOTES.append(first[0] if first else f"команда завершилась с кодом {rc}")
    return out

def take_notes():
    if not NOTES:
        return ""
    uniq = list(dict.fromkeys(NOTES))
    NOTES.clear()
    text = "; ".join(uniq[:3])
    if len(uniq) > 3:
        text += f"; …ещё {len(uniq) - 3}"
    return text if text.startswith(("✔", "■")) else "⚠ " + text

def pattern(name=None):
    base = shlex.quote(MOUNT) + "/*/"
    return base + shlex.quote(name) if name else base

def sftp_url(remote):
    """sftp://хост/путь. FFmpeg/libssh НЕ декодирует %XX — путь отдаём как есть."""
    return f"sftp://{SSH_HOST}{remote}"

def sftp_safe(remote):
    """av_url_split обрывает путь на '?' и '#' — такие файлы только через cat."""
    return "#" not in remote and "?" not in remote

def full_path(path, disk):
    return f"{MOUNT}/{disk}/" + "/".join(path)

# ---------- вывод на экран ----------

def clean(s):
    """Строка, пригодная для curses: без суррогатов и управляющих символов."""
    s = s.encode("utf-8", "replace").decode("utf-8")
    return "".join(c if c.isprintable() else "·" for c in s)

def add_line(win, y, text, attr=0, x=0):
    h, w = win.getmaxyx()
    if not 0 <= y < h or w < 2 or not 0 <= x < w - 1:
        return
    try:
        win.addstr(y, x, clean(text)[: w - 1 - x], attr)
    except (curses.error, UnicodeEncodeError):
        pass

def cache_dir():
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    d = os.path.join(base, "diskmap")
    os.makedirs(d, mode=0o700, exist_ok=True)
    st = os.lstat(d)                      # именно lstat: симлинк не разыменовываем
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise RuntimeError(f"каталог кэша небезопасен: {d}")
    if st.st_mode & 0o077:
        os.chmod(d, 0o700)
    return d

def temp_log(prefix):
    """(файл для stdout/stderr, путь). При сбое кэша — (DEVNULL, None)."""
    try:
        fd, path = tempfile.mkstemp(dir=cache_dir(), prefix=prefix)
        return os.fdopen(fd, "wb"), path
    except (OSError, RuntimeError):
        return subprocess.DEVNULL, None

def cache_name(remote, name):
    digest = hashlib.sha1(remote.encode("utf-8", "surrogateescape")).hexdigest()[:16]
    stem, ext_ = os.path.splitext(name)
    stem = re.sub(r"[^\w.-]+", "_", stem)[:60]
    ext_ = re.sub(r"[^\w.]+", "", ext_)[:10]
    return f"{digest}-{stem}{ext_}"

def prune_cache(d, limit=CACHE_LIMIT, age=CACHE_AGE):
    now, entries, total = time.time(), [], 0
    try:
        with os.scandir(d) as it:
            for e in it:
                try:
                    st = e.stat(follow_symlinks=False)
                except OSError:
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue
                if e.name.startswith(TEMP_PREFIXES):   # логи, плейлисты, недокачки
                    if now - st.st_mtime > 86400:
                        _unlink(e.path)
                    continue
                entries.append((st.st_mtime, st.st_size, e.path))
    except OSError:
        return
    for mtime, size, p in sorted(entries, reverse=True):
        total += size
        if now - mtime > age or total > limit:
            _unlink(p)

def fetch_to_cache(remote, dst, timeout, cancelled=None):
    """Атомарно скачивает файл по SSH; при cancelled() останавливает и ssh, и его потомков."""
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(dst), prefix=".part-")
    argv = ["ssh", *SSH_OPTS, SSH_HOST, f"cat -- {shlex.quote(remote)}"]
    proc = None
    try:
        with os.fdopen(fd, "wb") as f, tempfile.TemporaryFile() as errf:
            proc = subprocess.Popen(
                argv, stdout=f, stderr=errf, stdin=subprocess.DEVNULL,
                start_new_session=True,
            )
            deadline = time.monotonic() + timeout if timeout is not None else None
            while proc.poll() is None:
                if cancelled is not None and cancelled():
                    _signal(proc, signal.SIGTERM)
                    try:
                        proc.wait(timeout=1)
                    except subprocess.TimeoutExpired:
                        _signal(proc, signal.SIGKILL)
                        proc.wait()
                    raise InterruptedError("загрузка отменена")

                remaining = None if deadline is None else deadline - time.monotonic()
                if remaining is not None and remaining <= 0:
                    _signal(proc, signal.SIGTERM)
                    try:
                        proc.wait(timeout=1)
                    except subprocess.TimeoutExpired:
                        _signal(proc, signal.SIGKILL)
                        proc.wait()
                    raise subprocess.TimeoutExpired(argv, timeout)

                try:
                    proc.wait(timeout=min(0.1, remaining) if remaining is not None else 0.1)
                except subprocess.TimeoutExpired:
                    pass

            # Не публикуем файл, если отмена пришла одновременно с завершением ssh.
            if cancelled is not None and cancelled():
                raise InterruptedError("загрузка отменена")

            if proc.returncode:
                errf.seek(0)
                msg = errf.read().decode(errors="surrogateescape").strip()
                raise RuntimeError(msg or f"cat вернул код {proc.returncode}")
        os.replace(tmp, dst)              # атомарно; готовый файл всегда целый
    except BaseException:
        if proc is not None and proc.poll() is None:
            _signal(proc, signal.SIGKILL)
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
        _unlink(tmp)
        raise

# ---------- процессы ----------

def reap(procs):
    """Дожидается фоновых проигрывателей и удаляет завершившиеся из PLAYING."""
    def wait_and_forget():
        for p in procs:
            try:
                p.wait()
            finally:
                try:
                    PLAYING.remove(p)
                except ValueError:
                    pass

    threading.Thread(target=wait_and_forget, daemon=True).start()

def playing_now():
    return any(p.poll() is None for p in PLAYING)

def _signal(p, sig):
    """Сигнал всей группе: очередь — это sh + ssh + mpv, а не один процесс."""
    try:
        pgid = os.getpgid(p.pid)
    except OSError:
        pgid = None
    try:
        if pgid is not None and pgid != os.getpgrp():
            os.killpg(pgid, sig)
        else:
            p.send_signal(sig)
    except OSError:
        pass

def _kill_wait(procs):
    deadline = time.monotonic() + 3
    for p in procs:
        try:
            p.wait(timeout=max(0.05, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            _signal(p, signal.SIGKILL)
            try:
                p.wait()
            except OSError:
                pass

def stop_playback():
    procs = list(PLAYING)
    PLAYING.clear()
    alive = [p for p in procs if p.poll() is None]
    for p in alive:
        _signal(p, signal.SIGTERM)
    if alive:
        threading.Thread(target=_kill_wait, args=(alive,), daemon=True).start()
    return len(alive)

def _error_line(path, limit=8000, head=False):
    """Осмысленная строка из лога: сперва ищем похожую на ошибку.
    head=True — первые две строки (у unzip/7z причина обычно в начале, итог в конце)."""
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - limit))
            data = f.read()
    except OSError:
        return ""
    lines = [s.strip() for s in data.decode(errors="surrogateescape").splitlines() if s.strip()]
    if not lines:
        return ""
    if head:
        return clean(" ".join(lines[:2]))[:200]
    marks = ("error", "failed", "refus", "unsafe", "no such", "cannot", "can't", "unable",
             "ошибк", "не удал")
    bad = [s for s in lines if any(m in s.lower() for m in marks)]
    rest = [s for s in lines if not s.startswith("Exiting")]
    return clean((bad or rest or lines)[-1])[:200]

def spawn_player(argv, label, cleanup=()):
    """mpv отдельной сессией; лог в файл, при ненулевом коде — причина в NOTES.
    Возвращает '' или текст ошибки запуска."""
    err, log = temp_log("log-")
    p, fail = start(argv, stdout=err, stderr=err)
    if err is not subprocess.DEVNULL:
        err.close()
    if fail:
        for f in (*cleanup, *([log] if log else [])):
            _unlink(f)
        return fail
    PLAYING.append(p)

    def watch():
        try:
            rc = p.wait()
            if rc > 0:                    # <0 — наш SIGTERM/SIGKILL, не ошибка
                hint = _error_line(log) if log else ""
                note = f"{label}: mpv код {rc}" + (f" — {hint}" if hint else "")
                if log and KEEP_LOG:
                    note += f" [лог: {log}]"
                NOTES.append(note)
        finally:
            for f in (*cleanup, *([log] if log and not KEEP_LOG else [])):
                _unlink(f)
            try:
                PLAYING.remove(p)
            except ValueError:
                pass

    threading.Thread(target=watch, daemon=True).start()
    return ""

def write_playlist(entries):
    """entries: [(url|путь, заголовок)] → временный .m3u; mpv берёт имена из #EXTINF."""
    fd, path = tempfile.mkstemp(dir=cache_dir(), prefix="playlist-", suffix=".m3u")
    with os.fdopen(fd, "wb") as f:
        f.write(b"#EXTM3U\n")
        for target, title in entries:
            # surrogateescape сохраняет исходные байты имён не в UTF-8
            f.write(f"#EXTINF:0,{clean(title)}\n{target}\n".encode("utf-8", "surrogateescape"))
    return path

def fmt_time(sec):
    sec = int(max(sec, 0))
    h, rest = divmod(sec, 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"

def human(n):
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if n < 1024 or unit == "TiB":
            return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
        n /= 1024

# ---------- список папок и дерево ----------

__all__ = [name for name in globals() if not name.startswith("__")]
__all__ += ["_unlink", "_signal", "_kill_wait", "_error_line"]
