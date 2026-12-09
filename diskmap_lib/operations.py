"""Открытие файлов, буфер обмена, переименование, rsync и удаление."""
from .common import *
from .media import play, view_many
from .archives import extracting_now
from .tree import sort_items
from .dialogs import confirm_lines, confirm_rename, prompt_edit, run_in_terminal

def files_under(node, path):
    """Все файлы (листья) внутри узла дерева."""
    for name, child in sort_items(node, path):
        p = path + (name,)
        if child is None:
            yield p
        else:
            yield from files_under(child, p)

def pick(rows, lo, hi, disks, dirs=False):
    """[(path, disk)] из выделенных строк. По умолчанию — только файлы, папки
    раскрываются рекурсивно; dirs=True — строки как есть (для копирования путей)."""
    out, seen = [], set()
    for p, _, _, child in rows[lo:hi + 1]:
        cand = [p] if (child is None or dirs) else files_under(child, p)
        for q in cand:
            disk = first_disk(disks, q)
            if disk and q not in seen:
                seen.add(q)
                out.append((q, disk))
    return out

def open_picked(stdscr, picked):
    """picked: [(path, disk)] — раскладываем по типам и запускаем."""
    media, images, texts, skipped = [], [], [], []
    for path, disk in picked:
        name, e = path[-1], ext(path[-1])
        item = (full_path(path, disk), name, disk)
        if e in MEDIA_EXT:
            media.append(item)
        elif e in IMAGE_EXT:
            images.append(item)
        elif e in TXT_EXT:
            texts.append(item)
        else:
            skipped.append(name)
    msgs = []
    edited = False
    if media:
        msgs.append(play(media))
    if images:
        msgs.append(view_many(stdscr, images))
    if texts:
        # Успешное редактирование само запросит пересканирование через AUTO_RESCAN.
        result = edit_text_files(stdscr, texts)
        if result:
            msgs.append(result)
        else:
            edited = True
    if len(skipped) == 1 and not msgs:
        msgs.append(f"{skipped[0]}: не похоже на поддерживаемый тип")
    elif skipped:
        msgs.append(f"пропущено: {len(skipped)}")
    if msgs:
        return "; ".join(msg for msg in msgs if msg)
    return "" if edited else "нечего открывать"

# ---------- буфер обмена ----------

def clip_command():
    """Команда буфера обмена: из DISKMAP_CLIP или первая установленная из известных."""
    if CLIP_CMD:
        try:
            return shlex.split(CLIP_CMD) or None
        except ValueError:                     # незакрытая кавычка в DISKMAP_CLIP
            return None
    x11 = [["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]]
    wayland = [["wl-copy"]]
    order = wayland + x11 if os.environ.get("WAYLAND_DISPLAY") else x11 + wayland
    for argv in order:
        if shutil.which(argv[0]):
            return argv
    return None

def to_clipboard(text):
    """Кладёт текст в буфер машины, где запущен diskmap. '' — успех, иначе причина."""
    argv = clip_command()
    if not argv:
        return "нет программы буфера обмена: нужен xclip, xsel или wl-copy"
    # stderr — в файл, не в pipe: xclip/wl-copy форкаются и держат дескриптор,
    # из-за чего чтение pipe могло бы никогда не закончиться
    err_file, err_path = temp_log("clip-")
    try:
        p = subprocess.run(argv, input=text.encode("utf-8", "surrogateescape"),
                           stdout=subprocess.DEVNULL, stderr=err_file,
                           timeout=CLIP_TIMEOUT, start_new_session=True)
    except FileNotFoundError:
        return f"не найдена программа: {argv[0]}"
    except subprocess.TimeoutExpired:
        return f"{argv[0]}: не ответил за {CLIP_TIMEOUT:.0f} с"
    except OSError as e:
        return f"буфер обмена: {e}"
    finally:
        if err_file is not subprocess.DEVNULL:
            err_file.close()
    msg = ""
    if p.returncode:
        hint = _error_line(err_path) if err_path else ""
        msg = f"{argv[0]}: " + (hint or f"код {p.returncode}")
    if err_path:
        _unlink(err_path)
    return msg

def copy_paths(picked):
    """picked: [(path, disk)] — пути в буфер обмена, по одному на строку."""
    if not picked:
        return "нечего копировать"
    lines = [full_path(p, disk) for p, disk in picked]
    err = to_clipboard("\n".join(lines))
    if err:
        return err
    return f"📋 {lines[0]}" if len(lines) == 1 else f"📋 {len(lines)} путей в буфере обмена"

# ---------- переименование ----------

KEY_RENAME = ("R", "KEY_F(2)")

TOP_MSG = "верхнюю папку переименовывать нельзя"

def name_error(name, old):
    """Почему такое имя не годится, или ''."""
    if not name:
        return "имя не может быть пустым"
    if name == old:
        return "имя не изменилось"
    if "/" in name:
        return "в имени не должно быть «/» — это переименование, а не перенос"
    if name in (".", ".."):
        return "недопустимое имя"
    if any(not c.isprintable() for c in name):
        return "в имени есть невидимые символы"
    return ""


# ---------- массовое переименование через редактор ----------

KEY_BULK = ("B",)

BULK_MAX = 120000        # предел длины одной команды: аргумент exec ограничен 128 КиБ

BULK_EOF = "__diskmap_names__"

def editor_argv():
    """Локальный редактор: DISKMAP_EDITOR → VISUAL → EDITOR → vim."""
    for var in ("DISKMAP_EDITOR", "VISUAL", "EDITOR"):
        argv = env_split(var)                  # битые кавычки — пропускаем переменную
        if argv:
            return argv
    return ["vim"]

def remote_editor_argv():
    """Редактор на SSH-хосте. По умолчанию nano; настройка: DISKMAP_REMOTE_EDITOR."""
    raw = os.environ.get("DISKMAP_REMOTE_EDITOR", "").strip()
    if not raw:
        return ["nvim"], ""
    try:
        argv = shlex.split(raw)
    except ValueError as e:
        return None, f"DISKMAP_REMOTE_EDITOR: {e}"
    if not argv:
        return None, "DISKMAP_REMOTE_EDITOR: команда редактора пуста"
    return argv, ""

def edit_text_files(stdscr, items):
    """Открывает .txt непосредственно на сервере через SSH -tt, без локальной копии.

    items: [(remote_path, name, disk)]. Для локального режима запускает редактор напрямую.
    После выхода перечитывает дерево: редактор мог изменить размер и mtime файла.
    """
    if not items:
        return "нечего редактировать"
    paths = [remote for remote, _, _ in items]
    if SSH_HOST:
        editor, error = remote_editor_argv()
        if error:
            return error
        # SSH передаёт remote command удалённой оболочке одной строкой. Каждый аргумент,
        # включая имена с пробелами, кавычками, '$', ';', '#' и т.п., shell-экранируется.
        remote_cmd = "exec " + shlex.join([*editor, *paths])
        argv = ["ssh", "-tt", *SSH_OPTS, SSH_HOST, remote_cmd]
        label = "удалённый редактор"
    else:
        editor = editor_argv()
        argv = [*editor, *paths]
        label = "редактор"

    rc, error = run_in_terminal(stdscr, argv)
    if error:
        return error
    if rc:
        note = f"⚠ {label} завершился с кодом {rc}; перечитываю каталог"
    else:
        note = f"✔ {label} закрыт; перечитываю каталог"
    AUTO_RESCAN.append(note)
    return ""

def edit_names(stdscr, names):
    """Редактор со списком имён (по строке). → (строки, '') или (None, ошибка)."""
    argv = editor_argv()
    try:
        fd, path = tempfile.mkstemp(dir=cache_dir(), prefix="rename-", suffix=".txt")
    except (OSError, RuntimeError) as e:
        return None, f"кэш недоступен: {e}"
    with os.fdopen(fd, "wb") as f:
        f.write(("\n".join(names) + "\n").encode("utf-8", "surrogateescape"))
    rc, error = run_in_terminal(stdscr, [*argv, path])
    if error:
        _unlink(path)
        return None, error
    try:
        with open(path, "rb") as f:
            text = f.read().decode("utf-8", "surrogateescape")
    except OSError as e:
        return None, f"не удалось прочитать список: {e}"
    finally:
        _unlink(path)
    if rc:
        return None, f"{argv[0]}: код {rc} — переименование отменено"
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()                            # последний перевод строки — не пустая строка
    return lines, ""

def bulk_targets(tree, path, child, ok=None):
    """Строки для B без выделения: содержимое папки под курсором или сам файл."""
    if child is None:
        return [path]
    node = tree
    for part in path:
        node = node[part]
    return [path + (name,) for name, _ in sort_items(node, path)
            if ok is None or ok(path + (name,))]

def bulk_from_lines(paths, lines):
    """Строки из редактора → ([(путь, новое имя)] только изменённые, ошибка)."""
    if len(lines) != len(paths):
        return None, f"строк стало {len(lines)} вместо {len(paths)} — отмена"
    items = []
    for path, line in zip(paths, lines):
        new = line.rstrip("\r")                # редактор мог сохранить с CRLF
        if new != path[-1]:
            items.append((path, new))
    if not items:
        return None, "изменений нет"
    return items, ""

def bulk_errors(items, tree):
    """Проверки до отправки на диски: имена, дубли, занятые имена в дереве."""
    errs, seen, moving = [], set(), {p for p, _ in items}
    for path, new in items:
        if not new.strip():
            errs.append(f"{path[-1]}: пустое имя")
            continue
        err = name_error(new, path[-1])
        if err:
            errs.append(f"{path[-1]}: {err}")
            continue
        key = path[:-1] + (new,)
        if key in seen:
            errs.append(f"{new}: два раза в списке")
        seen.add(key)
        node = tree
        for part in path[:-1]:
            node = node[part]
        if new in node and key not in moving:
            errs.append(f"{new}: уже есть в {'/'.join(path[:-1])}")
    return errs

def bulk_pairs(items, disks):
    """[(src, dst, метка, allow)] по всем дискам + карта меток [(путь, имя, диск)].
    allow=1 — цель занята, но сама уезжает в этом же списке (обмен именами)."""
    srcs = {full_path(p, d) for p, _ in items for d in disks.get(p, ())}
    pairs, labels = [], []
    for path, new in items:
        for disk in sorted(disks.get(path, ())):
            src = full_path(path, disk)
            dst = full_path(path[:-1] + (new,), disk)
            pairs.append((src, dst, str(len(pairs)), "1" if dst in srcs else "0"))
            labels.append((path, new, disk))
    return pairs, labels

def bulk_script(pairs):
    # Переименование в две фазы: сперва временные имена, затем конечные.
    # mv -n может вернуть 0, ничего не переместив; после него проверяем device+inode.
    rows = "".join(f"{src}\t{dst}\t{i}\t{allow}\n"
                   for src, dst, i, allow in pairs)
    lines = [
        "TAB=$(printf '\\t')",
        "move_noclobber() {",
        "    from=$1; to=$2",
        '    [ -e "$from" ] || [ -L "$from" ] || return 1',
        "    before=$(stat -c '%d:%i' -- \"$from\" 2>/dev/null) || return 1",
        '    [ -n "$before" ] || return 1',
        '    mv -nT -- "$from" "$to" 2>/dev/null || return 1',
        "    after=$(stat -c '%d:%i' -- \"$to\" 2>/dev/null) || return 1",
        '    [ "$before" = "$after" ] || return 1',
        '    if [ -e "$from" ] || [ -L "$from" ]; then',
        "        current=$(stat -c '%d:%i' -- \"$from\" 2>/dev/null) || current=",
        '        [ "$current" != "$before" ] || return 1',
        '    fi',
        '    return 0',
        '}',
        "busy=0",
    ]

    def read_rows(body):
        lines.append('while IFS="$TAB" read -r s d i a; do')
        lines.extend(body)
        lines.extend((f"done <<'{BULK_EOF}'", rows.rstrip("\n"), BULK_EOF))

    read_rows([
        '    [ -n "$s" ] || continue',
        '    t="$s.diskmap-$$-$i"',
        '    if [ -e "$t" ] || [ -L "$t" ]; then',
        '        printf \'ERR %s временное имя занято\\n\' "$i"; busy=1; continue',
        '    fi',
        '    if [ "$a" = 0 ] && { [ -e "$d" ] || [ -L "$d" ]; } && ! [ "$s" -ef "$d" ]; then',
        '        printf \'BUSY %s\\n\' "$i"; busy=1',
        '    fi',
    ])
    lines.extend([
        'if [ "$busy" = 0 ]; then',
        '    fail_at=-1',
    ])
    read_rows([
        '        [ -n "$s" ] || continue',
        '        t="$s.diskmap-$$-$i"',
        '        if move_noclobber "$s" "$t"; then',
        '            :',
        '        else',
        '            printf \'ERR %s не удалось безопасно переместить во временное имя\\n\' "$i"',
        '            fail_at="$i"; break',
        '        fi',
    ])
    lines.append('    if [ "$fail_at" -ge 0 ]; then')
    read_rows([
        '            [ -n "$s" ] || continue',
        '            t="$s.diskmap-$$-$i"',
        '            if [ -e "$t" ] || [ -L "$t" ]; then',
        '                if ! move_noclobber "$t" "$s"; then',
        '                    printf \'ERR %s откат не удался; файл сохранён как %s\\n\' "$i" "$t"',
        '                fi',
        '            fi',
    ])
    lines.append('    else')
    read_rows([
        '            [ -n "$s" ] || continue',
        '            t="$s.diskmap-$$-$i"',
        '            if move_noclobber "$t" "$d"; then',
        '                printf \'OK %s\\n\' "$i"',
        '            else',
        '                printf \'ERR %s цель занята или перемещение не удалось\\n\' "$i"',
        '                if ! move_noclobber "$t" "$s"; then',
        '                    printf \'ERR %s откат не удался; файл сохранён как %s\\n\' "$i" "$t"',
        '                fi',
        '            fi',
    ])
    lines.extend(['    fi', 'fi'])
    return "\n".join(lines)

def rekey_many(mapping, changes):
    """Переносит ключи-пути по списку [(old, new)] разом: сначала снимаем все старые,
    потом ставим новые — иначе обмен a↔b затрёт соседа."""
    moved = {}
    for old, new in changes:
        n = len(old)
        for k in list(mapping):
            if k[:n] == old:
                moved[new + k[n:]] = mapping.pop(k)
    mapping.update(moved)

def rekey_paths_many(paths, changes):
    """То же для множества путей (раскрытые каталоги)."""
    out = set()
    for p in paths:
        for old, new in changes:
            n = len(old)
            if p[:n] == old:
                p = new + p[n:]
                break
        out.add(p)
    return out

def move_subtrees(tree, disks, sizes, changes):
    """Переносит несколько узлов одной папки разом (обмен именами безопасен)."""
    node = tree
    for part in changes[0][0][:-1]:
        node = node[part]
    taken = {}
    for old, _ in changes:
        if old[-1] in node:
            taken[old[-1]] = node.pop(old[-1])
    for old, new in changes:
        if old[-1] in taken:
            node[new[-1]] = taken[old[-1]]
    rekey_many(disks, changes)
    rekey_many(sizes, changes)
    rekey_many(TIMES, changes)

def bulk_rename(stdscr, tree, disks, sizes, paths):
    """Правка имён в редакторе для строк из одной папки (файлы и каталоги вперемешку).
    → (сообщение, итог, [(старый путь, новый путь)]); итог: ok / fail / rescan."""
    if not paths:
        return "нечего переименовывать", "fail", []
    if any(len(p) < 2 for p in paths):
        return TOP_MSG, "fail", []
    if len({p[:-1] for p in paths}) != 1:
        return "выделены строки из разных папок — B правит имена внутри одной папки", "fail", []
    # в heredoc уходит полный путь, так что табы и переводы строк опасны в любой его части
    usable = [p for p in paths if not any(c in part for part in p for c in "\n\r\t")]
    skipped = len(paths) - len(usable)
    if not usable:
        return "имена с табами/переводами строк в редакторе не правятся", "fail", []
    lines, err = edit_names(stdscr, [p[-1] for p in usable])
    if err:
        return err, "fail", []
    items, err = bulk_from_lines(usable, lines)
    if err:
        return err, "fail", []
    errs = bulk_errors(items, tree)
    if errs:
        text = "; ".join(errs[:3])
        return text + (f"; …ещё {len(errs) - 3}" if len(errs) > 3 else ""), "fail", []
    if not confirm_rename(stdscr, items, disks):
        return "переименование отменено", "fail", []
    return apply_renames(tree, disks, sizes, items, skipped)

def apply_renames(tree, disks, sizes, items, skipped=0):
    """Общий путь для R и B: items [(путь, новое имя)] одной папки → скрипт на дисках →
    правка дерева. → (сообщение, итог, [(старый путь, новый путь)]); итог: ok / fail / rescan."""
    pairs, labels = bulk_pairs(items, disks)
    if not pairs:
        return "не найдены диски для этих строк", "fail", []
    script = bulk_script(pairs)
    if len(script.encode("utf-8", "surrogateescape")) > BULK_MAX:
        return f"слишком много имён для одной команды ({len(items)}) — правьте частями", "fail", []
    try:
        out = run(script)
    except RuntimeError as e:
        return f"переименование: {e}", "fail", []
    done, errs = set(), []
    for line in out.splitlines():
        status, _, rest = line.partition(" ")
        idx, _, text = rest.partition(" ")
        try:
            k = int(idx)
        except ValueError:
            continue
        if not 0 <= k < len(labels):
            continue
        path, new, disk = labels[k]
        if status == "OK":
            done.add(k)
        elif status == "BUSY":
            errs.append(f"{path[-1]} → {new} [{disk}]: имя занято")
        elif status == "ERR":
            hint = clean(text)                 # у mv причина в конце строки
            hint = hint if len(hint) <= 100 else "…" + hint[-99:]
            errs.append(f"{path[-1]} [{disk}]: {hint or 'mv не сработал'}")
    if len(done) == len(pairs):
        changed = [(p, p[:-1] + (n,)) for p, n in items]
        if len(items) == 1:               # диски берём до переноса ключей
            ds = ", ".join(sorted(disks.get(items[0][0], ())))
            note = f"✎ {items[0][1]} [{ds}]"
        else:
            note = f"✎ переименовано: {len(items)}"
        move_subtrees(tree, disks, sizes, changed)
        if skipped:
            note += f" (пропущено {skipped})"
        return note, "ok", changed
    text = "; ".join(errs[:3]) or "переименование не удалось"
    if len(errs) > 3:
        text += f"; …ещё {len(errs) - 3}"
    if done:
        return f"переименовано частично ({len(done)} из {len(pairs)}); {text}", "rescan", []
    return text, "fail", []

def rename_one(tree, disks, sizes, path, new):
    """R: одно имя — тот же путь, что и у B (проверки, двухфазный скрипт, откат)."""
    if len(path) < 2:
        return TOP_MSG, "fail", []
    if any(c in part for part in path for c in "\n\r\t"):
        return "имена с табами/переводами строк не правятся", "fail", []
    items = [(path, new)]
    errs = bulk_errors(items, tree)
    if errs:
        return errs[0], "fail", []
    return apply_renames(tree, disks, sizes, items)

# ---------- перемещение (rsync на самом сервере) ----------

KEY_MOVE = ("m",)
# -rlt: данные, симлинки, время. Владельца и права не трогаем — на exFAT/NTFS они вызывают
# ошибки. Для ext4 можно задать DISKMAP_RSYNC_OPTS="-a".

RSYNC_OPTS = env_split("DISKMAP_RSYNC_OPTS", "-rlt") or ["-rlt"]

# Глобальные опции используются и перемещением, и копированием. Не позволяем
# пользовательским параметрам удалять содержимое назначения или менять команду
# на удалённой стороне. Удаление источников разрешено только для штатного m.

RSYNC_SOURCE_REMOVAL_OPTIONS = {"--remove-source-files", "--remove-sent-files"}

RSYNC_BLOCKED_OPTIONS = RSYNC_SOURCE_REMOVAL_OPTIONS | {
    "--rsync-path", "--remote-option",
}

def rsync_option_error(options=None, *, allow_source_removal=False, operation="копирования"):
    """Текст ошибки для опасных глобальных опций rsync, иначе ''."""
    options = RSYNC_OPTS if options is None else options
    blocked = set(RSYNC_BLOCKED_OPTIONS)
    if allow_source_removal:
        blocked.difference_update(RSYNC_SOURCE_REMOVAL_OPTIONS)
    bad = []
    for option in options:
        name = option.split("=", 1)[0].lower()
        short_remote_option = (option.startswith("-") and not option.startswith("--")
                               and "M" in option[1:])
        blocked_long_prefix = (name.startswith("--") and any(
            candidate.startswith(name) for candidate in (*blocked, "--delete")
        ))
        if (name in blocked or name.startswith("--delete")
                or blocked_long_prefix or short_remote_option):
            bad.append(option)
    if not bad:
        return ""
    shown = ", ".join(dict.fromkeys(bad[:4]))
    more = f" и ещё {len(bad) - 4}" if len(bad) > 4 else ""
    return (f"опасные опции rsync для {operation}: {shown}{more}; "
            "уберите их из DISKMAP_RSYNC_OPTS")

def copy_option_error(options=None):
    """Текст ошибки, если глобальные опции rsync небезопасны для копирования."""
    return rsync_option_error(options, operation="копирования")

PARTIAL_DIR = ".rsync-partial"           # недокачанное лежит тут, а не под настоящим именем

MOVE_LEFT = "__diskmap_left__"

MOVE_FAST = "__diskmap_fast__"

PROG_RE = re.compile(r"^\s*([\d,]+)B?\s+(\d+)%")

RSYNC_SUMMARY_RE = re.compile(r"^(?:sent [\d,]+ bytes\s+received |total size is )")

SKIP_LINES = ("sending incremental file list", "building file list", "created directory ")

def is_rsync_status_line(line):
    """Отличает служебные строки rsync от имён файлов с похожими префиксами."""
    return (line in SKIP_LINES[:1]
            or line.startswith(SKIP_LINES[1:])
            or bool(RSYNC_SUMMARY_RE.match(line)))

def moving_now():
    return any(j["state"] == "run" and j.get("kind") == "move" for j in JOBS)

def has_ctl(s):
    return any(c in s for c in "\n\r\t")

def node_at(tree, path):
    node = tree
    for part in path:
        node = node[part]
    return node

def move_preflight(dest, names):
    """Проверка на сервере до запуска: есть ли rsync, папка назначения, свободное место
    и какие из names там уже есть (индексы). RuntimeError — сбой транспорта."""
    q = shlex.quote
    lines = [f"d={q(dest)}",
             "command -v rsync >/dev/null 2>&1 || echo NORSYNC",
             "p=$d",
             'while [ ! -d "$p" ] && [ "$p" != / ]; do p=$(dirname -- "$p"); done',
             'if [ -d "$d" ]; then echo DIR; else echo NODIR; fi',
             'df -Pk -- "$p" 2>/dev/null | awk \'NR==2 {print "FREE " $4}\'']
    for i, name in enumerate(names):
        t = f'"$d"/{q(name)}'
        lines.append(f'if [ -e {t} ] || [ -L {t} ]; then echo "EXISTS {i}"; fi')
    info = {"rsync": True, "dir": False, "free": None, "exists": []}
    for line in run("\n".join(lines)).splitlines():
        if line == "NORSYNC":
            info["rsync"] = False
        elif line == "DIR":
            info["dir"] = True
        elif line.startswith("FREE "):
            try:
                info["free"] = int(line[5:]) * 1024
            except ValueError:
                pass
        elif line.startswith("EXISTS "):
            try:
                info["exists"].append(int(line[7:]))
            except ValueError:
                pass
    return info

def move_script(srcs, dirs, dest, create):
    """sh-скрипт для сервера. Быстрый путь: если объект на той же файловой системе, что и
    назначение, и такого имени там нет — `mv -nT` (без перезаписи, с точной трактовкой цели).
    Всё остальное — rsync с удалением источника после успешной передачи;
    затем (только при коде 0) подсчёт оставшегося и удаление пустых папок-источников.
    --ignore-existing: ничего в назначении не перезаписываем; такие файлы остаются в источнике."""
    q = shlex.quote
    opts = " ".join(q(o) for o in RSYNC_OPTS)
    dq = q(dest.rstrip("/") + "/")
    lines = []
    if create:
        lines.append(f"mkdir -p -- {q(dest)} || exit 99")
    lines += [
        f"dd=$(stat -c %d -- {q(dest)} 2>/dev/null)",
        "fast=0",
        # Проверяем результат mv -nT по inode: код 0 не гарантирует перенос.
        "move_noclobber() {",
        "    from=$1; to=$2",
        '    [ -e "$from" ] || [ -L "$from" ] || return 1',
        "    before=$(stat -c %d:%i -- \"$from\" 2>/dev/null) || return 1",
        '    [ -n "$before" ] || return 1',
        '    mv -nT -- "$from" "$to" 2>/dev/null || return 1',
        '    [ ! -e "$from" ] && [ ! -L "$from" ] || return 1',
        "    after=$(stat -c %d:%i -- \"$to\" 2>/dev/null) || return 1",
        '    [ "$before" = "$after" ]',
        "}",
        "set --",
    ]
    for src in srcs:
        lines.append(f's={q(src)}; t={dq}"$(basename -- "$s")"; '
                     'sd=$(stat -c %d -- "$s" 2>/dev/null)')
        lines.append('if [ -n "$dd" ] && [ "$sd" = "$dd" ] && [ ! -e "$t" ] && [ ! -L "$t" ] '
                     '&& move_noclobber "$s" "$t"; then fast=$((fast+1)); '
                     'else set -- "$@" "$s"; fi')
    lines += [
        f"printf '{MOVE_FAST}%s\\n' \"$fast\"",
        "rc=0",
        'if [ "$#" -gt 0 ]; then',
        "    rsync " + opts + " --no-inc-recursive --info=progress2,name1 --outbuf=N "
        f"--remove-source-files --ignore-existing --partial-dir={PARTIAL_DIR} "
        f'-- "$@" {dq}',
        "    rc=$?",
        "fi",
        'if [ "$rc" -eq 0 ]; then',
        "    left=0",
        '    if [ "$#" -gt 0 ]; then left=$(find "$@" ! -type d 2>/dev/null | wc -l); fi',
        f"    printf '{MOVE_LEFT}%s\\n' \"$left\"",
    ]
    if dirs:
        lines.append(f"    find {' '.join(q(x) for x in dirs)} -depth -type d -empty -delete 2>/dev/null")
    lines += ["fi", 'exit "$rc"']
    return "\n".join(lines)

def start_move(plan, dest, create, total):
    """plan: [(путь, диск, источник, это_папка)]. Запускает rsync в фоне; прогресс — в JOBS
    (статус-бар), итог — в NOTES. Возвращает текст для футера."""
    if deleting_now():
        return "идёт удаление — перемещение недоступно (x — остановить)"
    option_error = rsync_option_error(allow_source_removal=True, operation="перемещения")
    if option_error:
        return f"перемещение: {option_error}"
    srcs = [src for _, _, src, _ in plan]
    dirs = [src for _, _, src, is_dir in plan if is_dir]
    script = move_script(srcs, dirs, dest, create)
    if SSH_HOST:
        argv = ["ssh", *SSH_OPTS, "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=4",
                SSH_HOST, "sh -c " + shlex.quote(script)]
    else:
        argv = ["sh", "-c", script]
    errf, errpath = temp_log("log-")
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=errf, start_new_session=True)
    except OSError as e:
        if errpath:
            _unlink(errpath)
        return f"не удалось запустить: {e}"
    finally:
        if errf is not subprocess.DEVNULL:
            errf.close()

    n = len(plan)
    job = {"name": plan[0][0][-1] if n == 1 else f"{n} объектов", "cur": "",
           "done": 0, "total": total, "t0": time.monotonic(), "state": "run",
           "cancel": False, "src": None, "proc": proc, "phase": "move", "kind": "move", "fast": 0}
    JOBS[:] = [j for j in JOBS if j["state"] == "run"]
    JOBS.append(job)

    def handle(line, left):
        if not line:
            return left
        if line.startswith(MOVE_FAST):
            try:
                job["fast"] = int(line[len(MOVE_FAST):])
            except ValueError:
                pass
            return left
        if line.startswith(MOVE_LEFT):
            try:
                return int(line[len(MOVE_LEFT):])
            except ValueError:
                return left
        m = PROG_RE.match(line)
        if m:
            job["done"] = int(m.group(1).replace(",", ""))
            if not job["total"] and int(m.group(2)) > 0:        # размер неизвестен — по процентам
                job["total"] = job["done"] * 100 // int(m.group(2))
        elif not is_rsync_status_line(line):
            job["cur"] = os.path.basename(line.rstrip("/")) or line
        return left

    def worker():
        left, buf = None, b""
        try:
            while True:
                chunk = os.read(proc.stdout.fileno(), 4096)
                if not chunk:
                    break
                buf += chunk
                parts = re.split(rb"[\r\n]", buf)
                buf = parts.pop()
                for raw in parts:
                    left = handle(raw.decode("utf-8", "replace").strip(), left)
        except OSError:
            pass
        if buf:
            left = handle(buf.decode("utf-8", "replace").strip(), left)
        rc = proc.wait()
        err = _error_line(errpath) if errpath else ""
        if errpath:
            _unlink(errpath)
        if job["cancel"]:
            note = "■ перемещение отменено (часть файлов уже перенесена)"
        elif rc == 0 and left:
            note = (f"✔ перемещено в {dest}, но в источнике осталось файлов: {left} "
                    "(они уже были в назначении, их не трогали)")
        elif rc == 0:
            note = f"✔ перемещено в {dest}"
        else:
            note = (f"перемещение: rsync код {rc}" + (f" — {err}" if err else "") +
                    "; не перенесённое осталось на месте")
        if job["fast"] and rc == 0 and not job["cancel"]:
            note += f" (⚡ мгновенно: {job['fast']})"
        AUTO_RESCAN.append(note)              # браузер перечитает дерево и покажет итог
        job["state"] = "done"

    threading.Thread(target=worker, daemon=True).start()
    return ""                             # статус-бар в футере появится сам

def move_items(stdscr, tree, disks, sizes, paths):
    """m: спрашивает назначение на сервере, проверяет, показывает подтверждение и запускает
    перемещение в фоне. Переносятся копии со ВСЕХ дисков, где лежит строка; всё сливается
    в одну папку назначения без перезаписи."""
    if moving_now():
        return "перемещение уже идёт — x остановит его"
    if copying_now():
        return "идёт копирование — перемещение недоступно (x — остановить)"
    if deleting_now():
        return "идёт удаление — перемещение недоступно (x — остановить)"
    option_error = rsync_option_error(allow_source_removal=True, operation="перемещения")
    if option_error:
        return f"перемещение: {option_error}"
    if not paths:
        return "нечего перемещать"
    if any(len(p) < 2 for p in paths):
        return "верхнюю папку перемещать нельзя"
    chosen = set(paths)
    top = [p for p in dict.fromkeys(paths)                 # вложенные строки не нужны
           if not any(p[:i] in chosen for i in range(1, len(p)))]
    ds0 = disks.get(top[0])
    if not ds0:
        return f"{top[0][-1]}: не найден диск"
    base = f"{MOUNT}/{min(ds0)}/" + "/".join(top[0][:-1])
    text = prompt_edit(stdscr, "Переместить в [Tab]: ", base.rstrip("/") + "/",
                       completion_base=base)
    if not text:
        return "перемещение отменено"
    dest = posixpath.normpath(posixpath.join(base.rstrip("/") + "/", text))
    if has_ctl(dest):
        return "в пути назначения табы или переводы строк"
    if not dest.startswith(MOUNT + "/"):
        return f"назначение должно быть внутри {MOUNT}/"
    dest_disk = dest[len(MOUNT) + 1:].split("/")[0]

    plan, skipped, errs = [], 0, []
    for p in top:
        ds = disks.get(p, set())
        if not ds:
            errs.append(f"{p[-1]}: не найден диск")
            continue
        is_dir = isinstance(node_at(tree, p), dict)
        for disk in sorted(ds):                          # копии со ВСЕХ дисков
            src = full_path(p, disk)
            if has_ctl(src):
                errs.append(f"{p[-1]} [{disk}]: в пути табы или переводы строк")
            elif posixpath.dirname(src) == dest:
                skipped += 1
            elif dest == src or dest.startswith(src + "/"):
                errs.append(f"{p[-1]}: нельзя переместить папку в саму себя")
            else:
                plan.append((p, disk, src, is_dir))
    uniq = list(dict.fromkeys(p for p, _, _, _ in plan))   # строки дерева без дублей по дискам
    unames = [p[-1] for p in uniq]
    dup = sorted({n for n in unames if unames.count(n) > 1})
    if dup:
        errs.append(f"{', '.join(dup[:3])}: одинаковые имена в разных папках")
    if errs:
        return "; ".join(errs[:3]) + (f"; …ещё {len(errs) - 3}" if len(errs) > 3 else "")
    if not plan:
        return "всё уже лежит в этой папке"

    try:
        info = move_preflight(dest, [p[-1] for p, _, _, _ in plan])
    except RuntimeError as e:
        return f"перемещение: {e}"
    if not info["rsync"]:
        return "на сервере не найден rsync"

    multi = any(len(disks.get(p, ())) > 1 for p in uniq)
    # то, что уедет мгновенным mv (тот же диск, имени в назначении нет), в прогресс rsync не входит
    fast_idx = {i for i, (_, disk, _, _) in enumerate(plan)
                if disk == dest_disk and i not in info["exists"]}
    # у склеенной строки размер по дискам неизвестен (sizes — оценка сверху):
    # тогда общий объём не задаём, прогресс возьмётся из процентов rsync
    slow_total = 0 if multi else sum(sizes.get(p, 0) for i, (p, _, _, _) in enumerate(plan)
                                     if i not in fast_idx)
    total = sum(sizes.get(p, 0) for p in uniq)
    # свободное место нужно только для переноса на другой диск
    need = sum(sizes.get(p, 0) for p in uniq
               if any(d != dest_disk for d in disks.get(p, ())))
    low_space = info["free"] is not None and need > info["free"]
    if low_space and not multi:
        return f"не хватает места: нужно {human(need)}, свободно {human(info['free'])}"

    lines = [f"→ {dest}"]
    if not info["dir"]:
        lines.append("⚠ папки назначения нет — будет создана")
    if low_space:
        lines.append(f"⚠ места может не хватить: до {human(need)}, свободно {human(info['free'])}")
    clash = list(dict.fromkeys(plan[i][0][-1] for i in info["exists"] if 0 <= i < len(plan)))
    if clash:
        lines.append("⚠ уже есть в назначении, сливаем без перезаписи: "
                     + ", ".join(clash[:5]) + ("…" if len(clash) > 5 else ""))
    if multi:
        lines.append("ℹ переносим копии со всех дисков; одинаковые файлы с разных дисков "
                     "остаются в источнике")
    if skipped:
        lines.append(f"ℹ уже в этой папке, пропущено: {skipped}")
    if fast_idx:
        lines.append("ℹ ⚡ — мгновенно (тот же диск, без копирования)")
    for i, (p, disk, _, is_dir) in enumerate(plan):
        approx = "≤" if len(disks.get(p, ())) > 1 else " "
        lines.append(f"{'⚡' if i in fast_idx else ' '} {p[-1]}{'/' if is_dir else ''}"
                     f"  [{disk}]  {approx}{human(sizes.get(p, 0))}")
    if not confirm_lines(stdscr, lines,
                         f"Переместить {len(plan)} ({'≤' if multi else ''}{human(total)})? "
                         "y — да, любая другая — отмена"):
        return "перемещение отменено"
    return start_move(plan, dest, not info["dir"], slow_total)

# ---------- копирование к себе (rsync с сервера на этот ПК) ----------

KEY_COPY = ("c",)

def copying_now():
    return any(j["state"] == "run" and j.get("kind") == "copy" for j in JOBS)

def deleting_now():
    return any(j["state"] == "run" and j.get("kind") == "delete" for j in JOBS)

def nearest_existing(path):
    """Ближайший существующий предок (для замера свободного места)."""
    while path and not os.path.exists(path):
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    return path or "/"

def remote_has_rsync():
    """True/False; RuntimeError — сбой транспорта."""
    out = run("command -v rsync >/dev/null 2>&1 && echo OK || echo NO")
    return "OK" in out.split()

def copy_target_inside_source(source, dest):
    """True, если локальное назначение равно источнику или находится внутри него.

    realpath нужен, чтобы обнаруживать обход проверки через символьную ссылку
    или через симлинк в одном из родительских каталогов назначения.
    """
    source_real = os.path.realpath(source)
    dest_real = os.path.realpath(dest)
    try:
        return os.path.commonpath((source_real, dest_real)) == source_real
    except ValueError:                         # например, разные диски/тома
        return False

def copy_argv(sources, dest):
    """Команда rsync: источники (на сервере или локально) → папка dest на этом ПК.
    -s: пути с пробелами и кавычками не разбираются удалённым shell.
    Ничего не перезаписываем; недокачанное лежит в PARTIAL_DIR и докачивается."""
    option_error = copy_option_error()
    if option_error:
        raise ValueError(option_error)
    argv = ["rsync", *RSYNC_OPTS, "-s", "--no-inc-recursive",
            "--info=progress2,name1", "--outbuf=N",
            "--ignore-existing", f"--partial-dir={PARTIAL_DIR}"]
    if SSH_HOST:
        ssh = ["ssh", *SSH_OPTS, "-o", "ServerAliveInterval=15",
               "-o", "ServerAliveCountMax=4"]
        argv += ["-e", shlex.join(ssh)]
        sources = [f"{SSH_HOST}:{s}" for s in sources]
    return [*argv, "--", *sources, dest.rstrip("/") + "/"]

def start_copy(plan, dest, total):
    """plan: [(путь, диск, источник, это_папка)]. Копирует в фоне: по одному запуску rsync
    на диск. Прогресс — в JOBS (статус-бар), итог — в NOTES. Возвращает '' или ошибку."""
    if deleting_now():
        return "идёт удаление — копирование недоступно (x — остановить)"
    option_error = copy_option_error()
    if option_error:
        return f"копирование: {option_error}"
    try:
        os.makedirs(dest, exist_ok=True)
    except OSError as e:
        return f"{dest}: {e}"
    runs = {}
    for _, disk, src, _ in plan:
        runs.setdefault(disk, []).append(src)
    uniq = list(dict.fromkeys(p for p, _, _, _ in plan))
    # При неизвестном размере не выводим % из rsync: progress2 учитывает и файлы,
    # пропущенные --ignore-existing, поэтому такой процент может никогда не достичь 100.

    job = {"name": uniq[0][-1] if len(uniq) == 1 else f"{len(uniq)} объектов", "cur": "",
           "done": 0, "total": total, "t0": time.monotonic(), "state": "run",
           "cancel": False, "src": None, "proc": None, "phase": "get", "kind": "copy"}
    JOBS[:] = [j for j in JOBS if j["state"] == "run"]
    JOBS.append(job)

    def handle(line, base):
        """Строка вывода rsync → обновляет job. Возвращает байты текущего запуска или None."""
        if not line:
            return None
        m = PROG_RE.match(line)
        if m:
            cur = int(m.group(1).replace(",", ""))
            job["done"] = base + cur
            return cur
        if not is_rsync_status_line(line):
            job["cur"] = os.path.basename(line.rstrip("/")) or line
        return None

    def pump(proc, base):
        """Читает вывод rsync до конца. Возвращает последнее значение «передано»."""
        last, buf = 0, b""
        try:
            while True:
                chunk = os.read(proc.stdout.fileno(), 4096)
                if not chunk:
                    break
                buf += chunk
                parts = re.split(rb"[\r\n]", buf)
                buf = parts.pop()
                for raw in parts:
                    got = handle(raw.decode("utf-8", "replace").strip(), base)
                    if got is not None:
                        last = got
        except OSError:
            pass
        if buf:
            got = handle(buf.decode("utf-8", "replace").strip(), base)
            if got is not None:
                last = got
        try:
            proc.stdout.close()
        except OSError:
            pass
        return last

    def worker():
        errs, base, cancelled, warned = [], 0, False, False
        for disk, sources in runs.items():
            if job["cancel"]:
                cancelled = True
                break
            errf, errpath = temp_log("log-")
            try:
                proc = subprocess.Popen(copy_argv(sources, dest), stdin=subprocess.DEVNULL,
                                        stdout=subprocess.PIPE, stderr=errf,
                                        start_new_session=True)
            except (OSError, ValueError) as e:
                if errpath:
                    _unlink(errpath)
                errs.append(f"[{disk}]: не удалось запустить: {e}")
                continue
            finally:
                if errf is not subprocess.DEVNULL:
                    errf.close()
            job["proc"] = proc
            if job["cancel"]:                  # отмену нажали, пока процесс запускался
                _signal(proc, signal.SIGTERM)
            base += pump(proc, base)
            rc = proc.wait()
            err = _error_line(errpath) if errpath else ""
            if errpath:
                _unlink(errpath)
            if job["cancel"]:
                cancelled = True
                break
            if rc == 24:                       # файл исчез во время копирования
                warned = True
            elif rc:
                errs.append(f"[{disk}]: rsync код {rc}" + (f" — {err}" if err else ""))
        if cancelled:
            note = (f"■ копирование отменено (в {dest} может лежать недокачанное "
                    f"в {PARTIAL_DIR}; повторный запуск продолжит)")
        elif errs:
            note = ("копирование: " + "; ".join(errs[:2])
                    + (f"; …ещё {len(errs) - 2}" if len(errs) > 2 else "")
                    + "; повторный запуск докачает")
        elif warned:
            note = f"✔ скопировано в {dest} (часть файлов исчезла во время копирования)"
        else:
            note = f"✔ скопировано в {dest}"
        NOTES.append(note)                    # сначала сообщение, потом снимаем статус
        job["state"] = "done"

    threading.Thread(target=worker, daemon=True).start()
    return ""

def copy_items(stdscr, tree, disks, sizes, paths):
    """c: спрашивает локальную папку, проверяет, показывает подтверждение и копирует в фоне.
    Файл берётся с одного диска, папка — со всех (содержимое сливается без перезаписи)."""
    if copying_now():
        return "копирование уже идёт — x остановит его"
    if moving_now():
        return "идёт перемещение — копирование недоступно (x — остановить)"
    if deleting_now():
        return "идёт удаление — копирование недоступно (x — остановить)"
    option_error = copy_option_error()
    if option_error:
        return f"копирование: {option_error}"
    if not paths:
        return "нечего копировать"
    if not shutil.which("rsync"):
        return "на этом ПК не найден rsync"
    chosen = set(paths)
    top = [p for p in dict.fromkeys(paths)                 # вложенные строки не нужны
           if not any(p[:i] in chosen for i in range(1, len(p)))]

    text = prompt_edit(stdscr, "Копировать в: ", EXTRACT_DEFAULT)
    if not text:
        return "копирование отменено"
    dest = os.path.abspath(os.path.expanduser(text))
    if has_ctl(dest):
        return "в пути назначения табы или переводы строк"

    plan, errs = [], []
    for p in top:
        ds = disks.get(p)
        if not ds:
            errs.append(f"{p[-1]}: не найден диск")
            continue
        is_dir = isinstance(node_at(tree, p), dict)
        for disk in (sorted(ds) if is_dir else [min(ds)]):
            src = full_path(p, disk)
            if has_ctl(src):
                errs.append(f"{p[-1]} [{disk}]: в пути табы или переводы строк")
            elif not SSH_HOST and copy_target_inside_source(src, dest):
                errs.append(f"{p[-1]}: нельзя копировать папку в саму себя")
            else:
                plan.append((p, disk, src, is_dir))
    names = [p[-1] for p in top]
    dup = sorted({n for n in names if names.count(n) > 1})
    if dup:
        errs.append(f"{', '.join(dup[:3])}: одинаковые имена в разных папках")
    if errs:
        return "; ".join(errs[:3]) + (f"; …ещё {len(errs) - 3}" if len(errs) > 3 else "")

    if SSH_HOST:
        try:
            if not remote_has_rsync():
                return "на сервере не найден rsync"
        except RuntimeError as e:
            return f"копирование: {e}"
    try:
        free = shutil.disk_usage(nearest_existing(dest)).free
    except OSError as e:
        return f"{dest}: {e}"

    multi = any(is_dir and len(disks.get(p, ())) > 1 for p, _, _, is_dir in plan)
    total = sum(sizes.get(p, 0) for p in top)
    # Свободное место могло уменьшиться из-за .rsync-partial после прерванного
    # запуска. Полная оценка тогда завышает остаток, поэтому не блокируем докачку:
    # показываем предупреждение и оставляем окончательное решение пользователю.
    multi_source = any(len(disks.get(p, ())) > 1 for p in top)
    approx = "≤" if multi_source else ""
    lines = [f"→ {dest}   (свободно {human(free)})"]
    if not os.path.isdir(dest):
        lines.append("⚠ папки назначения нет — будет создана")
    if total > free:
        lines.append(f"⚠ места может не хватить: до {human(total)}")
    clash = [p[-1] for p in top if os.path.lexists(os.path.join(dest, p[-1]))]
    if clash:
        lines.append("⚠ уже есть в папке, существующие файлы не трогаем: "
                     + ", ".join(clash[:5]) + ("…" if len(clash) > 5 else ""))
    if multi:
        lines.append("ℹ папка есть на нескольких дисках — копируем со всех, одинаковое пропускается")
    for p in top:
        is_dir = isinstance(node_at(tree, p), dict)
        selected_disks = sorted({d for q, d, _, _ in plan if q == p})
        ds = ", ".join(selected_disks)
        mark = "≤" if len(disks.get(p, ())) > 1 else " "
        lines.append(f"  {p[-1]}{'/' if is_dir else ''}  [{ds}]  {mark}{human(sizes.get(p, 0))}")
        if not is_dir and len(disks.get(p, ())) > 1:
            lines.append(f"    ℹ копии есть на {', '.join(sorted(disks[p]))}; берём только с {ds}")
    if not confirm_lines(stdscr, lines,
                         f"Скопировать {len(top)} ({approx}{human(total)})? "
                         "y — да, любая другая — отмена"):
        return "копирование отменено"
    # При коллизиях progress2 включает размеры уже существующих файлов в знаменатель.
    # Поэтому показываем байты и неопределённый индикатор, а не ложный процент.
    progress_total = 0 if multi_source or clash else total
    return start_copy(plan, dest, progress_total)

# ---------- удаление выбранных объектов ----------

KEY_DELETE = ("d",)

def delete_source_allowed(src, disk):
    """True только для объекта строго внутри корня указанного диска в MOUNT."""
    if (not disk or disk in (".", "..") or "/" in disk
            or not posixpath.isabs(src)):
        return False
    mount = posixpath.normpath(MOUNT or "/")
    root = posixpath.normpath(posixpath.join(mount, disk))
    source = posixpath.normpath(src)
    return source.startswith(root.rstrip("/") + "/")

def delete_script(sources):
    """Удаляет только перечисленные пути; symlink удаляется как ссылка, не разыменовывается.

    Печатает START/OK/ERR/MISS с индексом для статуса и итогового сообщения.
    Все пути передаются как shell-литералы, rm получает -- перед ними.
    """
    lines = ["failed=0"]
    for i, src in enumerate(sources):
        lines.extend([
            f"s={shlex.quote(src)}",
            f"printf 'START {i}\\n'",
            'if [ -e "$s" ] || [ -L "$s" ]; then',
            f"    if rm -rf -- \"$s\"; then printf 'OK {i}\\n'; "
            f"else printf 'ERR {i}\\n'; failed=1; fi",
            f"else printf 'MISS {i}\\n'",
            "fi",
        ])
    lines.append('exit "$failed"')
    return "\n".join(lines)

def start_delete(plan):
    """plan: [(путь, диск, источник, это_папка)]. Удаляет в фоне и запускает пересканирование."""
    if extracting_now():
        return "идёт фоновая задача — удаление недоступно (x — остановить)"
    if not plan:
        return "нечего удалять"
    sources = []
    for path, disk, src, is_dir in plan:
        if len(path) == 1 and is_dir:
            return "отказ: верхнюю папку диска удалять нельзя"
        if has_ctl(src) or not delete_source_allowed(src, disk):
            return f"отказ: путь удаления вне диска {disk} или содержит управляющие символы: {src}"
        if src != full_path(path, disk):
            return f"отказ: путь не соответствует выбранному объекту: {src}"
        sources.append(src)

    script = delete_script(sources)
    if SSH_HOST:
        argv = ["ssh", *SSH_OPTS, "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=4",
                SSH_HOST, "sh -c " + shlex.quote(script)]
    else:
        argv = ["sh", "-c", script]
    errf, errpath = temp_log("log-")
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=errf, start_new_session=True)
    except OSError as e:
        if errpath:
            _unlink(errpath)
        return f"не удалось запустить удаление: {e}"
    finally:
        if errf is not subprocess.DEVNULL:
            errf.close()

    job = {"name": plan[0][0][-1] if len(plan) == 1 else f"{len(plan)} объектов",
           "cur": "", "done": 0, "total": len(plan), "t0": time.monotonic(),
           "state": "run", "cancel": False, "src": None, "proc": proc,
           "phase": "delete", "kind": "delete"}
    JOBS[:] = [j for j in JOBS if j["state"] == "run"]
    JOBS.append(job)

    outcomes = {"ok": 0, "err": 0, "miss": 0}

    def handle(line):
        status, _, raw_idx = line.partition(" ")
        if status == "START":
            try:
                idx = int(raw_idx)
                if 0 <= idx < len(plan):
                    job["cur"] = plan[idx][0][-1]
            except ValueError:
                pass
        elif status in ("OK", "ERR", "MISS"):
            try:
                idx = int(raw_idx)
            except ValueError:
                return
            if not 0 <= idx < len(plan):
                return
            outcomes[status.lower()] += 1
            job["done"] = sum(outcomes.values())

    def worker():
        buf = b""
        try:
            while True:
                chunk = os.read(proc.stdout.fileno(), 4096)
                if not chunk:
                    break
                buf += chunk
                parts = re.split(rb"[\r\n]", buf)
                buf = parts.pop()
                for raw in parts:
                    handle(raw.decode("utf-8", "replace").strip())
        except OSError:
            pass
        if buf:
            handle(buf.decode("utf-8", "replace").strip())
        try:
            proc.stdout.close()
        except OSError:
            pass
        rc = proc.wait()
        err = _error_line(errpath) if errpath else ""
        if errpath:
            _unlink(errpath)

        if job["cancel"]:
            note = (f"■ удаление прервано: удалено объектов {outcomes['ok']} из {len(plan)}; "
                    "часть текущей папки могла быть удалена")
        elif outcomes["err"] or rc:
            note = (f"удаление завершилось частично: успешно {outcomes['ok']} из {len(plan)}"
                    + (f"; {err}" if err else f"; код {rc}"))
        elif outcomes["miss"]:
            note = (f"✔ удалено объектов: {outcomes['ok']} "
                    f"(ещё {outcomes['miss']} уже отсутствовали)")
        else:
            note = f"✔ удалено объектов: {outcomes['ok']}"
        AUTO_RESCAN.append(note)
        job["state"] = "done"

    threading.Thread(target=worker, daemon=True).start()
    return ""

def delete_items(stdscr, tree, disks, sizes, paths):
    """d: безвозвратно удаляет выбранные объекты со всех дисков, где они существуют."""
    if extracting_now():
        return "идёт фоновая задача — удаление недоступно (x — остановить)"
    if not paths:
        return "нечего удалять"
    if any(len(p) == 1 and isinstance(node_at(tree, p), dict) for p in paths):
        return "верхнюю папку диска удалять нельзя"

    chosen = set(paths)
    top = [p for p in dict.fromkeys(paths)
           if not any(p[:i] in chosen for i in range(1, len(p)))]
    plan, errs = [], []
    for path in top:
        ds = disks.get(path, set())
        if not ds:
            errs.append(f"{path[-1]}: не найден диск")
            continue
        is_dir = isinstance(node_at(tree, path), dict)
        for disk in sorted(ds):                 # удаляем все физические копии этой строки
            src = full_path(path, disk)
            if has_ctl(src):
                errs.append(f"{path[-1]} [{disk}]: в пути табы или переводы строк")
            elif not delete_source_allowed(src, disk):
                errs.append(f"{path[-1]} [{disk}]: путь выходит за пределы диска")
            else:
                plan.append((path, disk, src, is_dir))
    if errs:
        return "; ".join(errs[:3]) + (f"; …ещё {len(errs) - 3}" if len(errs) > 3 else "")
    if not plan:
        return "нечего удалять"

    lines = ["⚠ УДАЛЕНИЕ БЕЗВОЗВРАТНОЕ — корзины нет"]
    if len(plan) != len(top):
        lines.append(f"ℹ будет удалено физических копий: {len(plan)}")
    for path in top:
        selected = [(disk, src, is_dir) for p, disk, src, is_dir in plan if p == path]
        disks_text = ", ".join(disk for disk, _, _ in selected)
        is_dir = isinstance(node_at(tree, path), dict)
        lines.append(f"  {path[-1]}{'/' if is_dir else ''}  [{disks_text}]  "
                     f"{human(sizes.get(path, 0))}")
        if len(selected) > 1:
            lines.append(f"    ℹ удалим копии со всех дисков: {disks_text}")
    question = (f"Безвозвратно удалить {len(top)} объектов / {len(plan)} копий? "
                "y — удалить, любая другая клавиша — отмена")
    if not confirm_lines(stdscr, lines, question):
        return "удаление отменено"
    return start_delete(plan)


# ---------- размеры ----------
