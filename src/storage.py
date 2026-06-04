"""Читання/запис JSON-стану та fingerprint для антиповтору.

Стан проєкту живе у звичайних JSON-файлах (config.json, state.json, sent.json) —
без БД. Запис атомарний, щоб переривання прогону не лишало пошкоджений файл.
"""

import hashlib
import json
import os
import tempfile


def load_json(path, default):
    """Прочитати JSON з ``path``; якщо файлу нема — повернути ``default``.

    ``default`` повертається як є (для відсутнього стану зазвичай ``{}`` або ``[]``).
    """
    if not os.path.exists(path):
        return default
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def save_json(path, data):
    """Атомарно записати ``data`` у ``path`` як JSON (UTF-8, без ASCII-екранування).

    Пишемо в тимчасовий файл у тому ж каталозі, робимо flush + fsync, далі
    ``os.replace`` (атомарний rename, у т.ч. на Windows). Якщо процес упаде під час
    запису — оригінальний файл лишається цілим.
    """
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)

    fd, tmp_path = tempfile.mkstemp(dir=directory, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


def make_fingerprint(title, link):
    """Стабільний sha256-хеш від нормалізованих назви+посилання.

    Основа антиповтору в sent.json: та сама можливість (однакові назва+лінк) дає
    той самий fingerprint між прогонами/тижнями.
    """
    normalized = f"{(title or '').strip().lower()}|{(link or '').strip().lower()}"
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()
