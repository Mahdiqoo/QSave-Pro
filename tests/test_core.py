#!/usr/bin/env python3
"""Headless tests for QSave Pro's core save/restore engine.

qsave.py is a single-file Tkinter app, but its save engine is plain
filesystem logic. These tests install a minimal tkinter stub (only enough
for the module-level class definitions to evaluate), import qsave, point its
paths at a temp directory, and exercise the engine end to end.

Run:  python tests/test_core.py
"""

import importlib.util
import json
import os
import shutil
import sys
import tempfile
import types
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
QSAVE_PATH = os.path.join(os.path.dirname(HERE), "qsave.py")

PASSED = []
FAILED = []


# --------------------------------------------------------------------------
# tkinter stub — just enough for qsave.py to import headlessly
# --------------------------------------------------------------------------
def _install_tkinter_stub():
    if "tkinter" in sys.modules:
        return
    tk = types.ModuleType("tkinter")

    class _Widget:
        def __init__(self, *a, **k):
            pass

    for name in ("Tk", "Toplevel", "Frame", "Canvas", "Label", "Entry",
                 "Text", "Menu", "Spinbox", "StringVar", "IntVar", "BooleanVar"):
        setattr(tk, name, type(name, (_Widget,), {}))
    for sub in ("ttk", "filedialog", "messagebox"):
        mod = types.ModuleType(f"tkinter.{sub}")
        setattr(tk, sub, mod)
        sys.modules[f"tkinter.{sub}"] = mod
    font_mod = types.ModuleType("tkinter.font")
    font_mod.Font = _Widget
    font_mod.families = lambda root=None: ()
    font_mod.nametofont = lambda name: None
    tk.font = font_mod
    sys.modules["tkinter.font"] = font_mod
    sys.modules["tkinter"] = tk


def _load_qsave():
    _install_tkinter_stub()
    spec = importlib.util.spec_from_file_location("qsave", QSAVE_PATH)
    qsave = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(qsave)
    return qsave


def _point_at(qsave, tmp):
    qsave.APP_DIR = tmp
    qsave.CONFIG_FILE = os.path.join(tmp, "qsave_config.json")
    qsave.QSAVES_DIR = os.path.join(tmp, "QSaves")
    qsave.SOUND_DIR = os.path.join(tmp, ".qsave_sounds")
    qsave.LOG_FILE = os.path.join(tmp, "qsave_activity.log")


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def _write(path, content):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)


def _read(path):
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def check(name, fn):
    try:
        fn()
        PASSED.append(name)
        print(f"  ok   {name}")
    except AssertionError as e:
        FAILED.append((name, str(e)))
        print(f"  FAIL {name}: {e}")
    except Exception as e:  # unexpected error = fail too
        FAILED.append((name, f"{type(e).__name__}: {e}"))
        print(f"  FAIL {name}: {type(e).__name__}: {e}")


# --------------------------------------------------------------------------
# tests
# --------------------------------------------------------------------------
def make_env(qsave):
    tmp = tempfile.mkdtemp(prefix="qsave_test_")
    _point_at(qsave, tmp)
    game = os.path.join(tmp, "game_saves")
    _write(os.path.join(game, "save.dat"), "v1")
    _write(os.path.join(game, "sub", "extra.dat"), "e1")
    preset = qsave.normalize_preset({"name": "Game A", "save_path": game, "max_saves": 2})
    return tmp, game, preset


def test_save_rotate_restore_undo(qsave):
    tmp, game, preset = make_env(qsave)
    try:
        # first save (also creates the pristine "_original" backup)
        ok, msg, slot1 = qsave.perform_quicksave(preset)
        assert ok, msg
        assert qsave.has_original_backup(preset), "original backup missing after first save"

        # rotate: save v2, then v3 with max_saves=2 -> v1's slot must roll off.
        # Slot *numbers* are recycled, so the folder slot1 may still exist —
        # but it must now hold v3's data, and no v1 data may remain anywhere.
        _write(os.path.join(game, "save.dat"), "v2")
        ok, msg, slot2 = qsave.perform_quicksave(preset)
        assert ok, msg
        _write(os.path.join(game, "save.dat"), "v3")
        ok, msg, slot3 = qsave.perform_quicksave(preset)
        assert ok, msg
        meta = qsave.load_meta(preset)
        assert len(meta["slots"]) == 2, f"expected 2 slots after rotation, got {len(meta['slots'])}"
        assert slot3["slot"] == slot1["slot"], "rotation should recycle the oldest slot number"
        assert _read(os.path.join(qsave.slot_folder(preset, slot1["slot"]), "save.dat")) == "v3", \
            "recycled slot folder does not hold the newest save"

        # live save moves on to v4; restoring latest must bring v3 back...
        _write(os.path.join(game, "save.dat"), "v4")
        ok, msg, _slot = qsave.restore_slot(preset)
        assert ok, msg
        assert _read(os.path.join(game, "save.dat")) == "v3", "restore-latest did not restore v3"
        assert _read(os.path.join(game, "sub", "extra.dat")) == "e1", "nested file lost"

        # ...and undo must bring v4 back
        ok, msg, _slot = qsave.undo_restore(preset)
        assert ok, msg
        assert _read(os.path.join(game, "save.dat")) == "v4", "undo did not restore v4"

        # undo stack empty now -> undo must fail cleanly with 3-tuple shape
        result = qsave.undo_restore(preset)
        assert len(result) == 3 and result[0] is False, f"bad undo_restore shape: {result!r}"

        # restore_original returns 3-tuple too
        result = qsave.restore_original(preset)
        assert len(result) == 3, f"bad restore_original shape: {result!r}"
        assert result[0] is True and _read(os.path.join(game, "save.dat")) == "v1"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_merge_vs_clean_restore(qsave):
    tmp, game, preset = make_env(qsave)
    try:
        ok, _, _ = qsave.perform_quicksave(preset)
        assert ok
        # user adds a new file AFTER the save; default merge restore keeps it
        _write(os.path.join(game, "new_file.dat"), "n")
        ok, msg, _ = qsave.restore_slot(preset, qsave.load_meta(preset)["slots"][0]["slot"])
        assert ok, msg
        assert os.path.isfile(os.path.join(game, "new_file.dat")), "merge restore dropped extra file"

        # clean restore wipes it
        preset["clean_restore"] = True
        ok, msg, _ = qsave.restore_slot(preset, qsave.load_meta(preset)["slots"][0]["slot"])
        assert ok, msg
        assert not os.path.isfile(os.path.join(game, "new_file.dat")), "clean restore kept extra file"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_export_zip_arcnames(qsave):
    tmp, game, preset = make_env(qsave)
    try:
        ok, _, slot = qsave.perform_quicksave(preset)
        assert ok
        dest = os.path.join(tmp, "export.zip")
        ok, msg = qsave.export_slot_zip(preset, slot, dest)
        assert ok, msg
        with zipfile.ZipFile(dest) as z:
            names = z.namelist()
        assert any(n.startswith("save/") for n in names), f"no save/ entries: {names}"
        assert all("\\" not in n for n in names), f"backslashes in zip names: {names}"
        assert "save/sub/extra.dat" in names, f"nested path wrong: {names}"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_import_zip_roundtrip_and_unique_shot_name(qsave):
    tmp, game, preset = make_env(qsave)
    try:
        ok, _, slot = qsave.perform_quicksave(preset)
        assert ok
        dest = os.path.join(tmp, "export.zip")
        ok, _ = qsave.export_slot_zip(preset, slot, dest)
        assert ok
        # Headless runs have no Pillow, so the export has no screenshot.png —
        # inject one so the import's screenshot handling gets exercised.
        with zipfile.ZipFile(dest, "a") as z:
            z.writestr("screenshot.png", b"\x89PNG fake bytes")
        ok, msg, imported = qsave.import_zip_as_slot(preset, dest)
        assert ok, msg
        assert imported["kind"] == "import" and imported["pinned"] is True
        shot = imported["screenshot"]
        assert shot and os.path.basename(shot).startswith("import_"), f"shot name: {shot}"
        assert os.path.isfile(os.path.join(qsave.preset_dir(preset), shot))
        folder = qsave.slot_folder(preset, imported["slot"])
        assert _read(os.path.join(folder, "sub", "extra.dat")) == "e1"
        # a second import must not collide with the first one's shot name
        ok, _, imported2 = qsave.import_zip_as_slot(preset, dest)
        assert ok and imported2["screenshot"] != shot, "import shot names collided"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _make_zip(path, entries):
    with zipfile.ZipFile(path, "w") as z:
        for name, data in entries:
            z.writestr(name, data)


def test_zip_slip_blocked(qsave):
    tmp = tempfile.mkdtemp(prefix="qsave_zip_")
    try:
        zp = os.path.join(tmp, "evil.zip")
        _make_zip(zp, [("../evil.txt", "boom"), ("save/ok.txt", "fine")])
        dest = os.path.join(tmp, "out")
        try:
            qsave._safe_extract_zip(zp, dest)
            assert False, "zip-slip archive was not rejected"
        except ValueError:
            pass
        assert not os.path.exists(os.path.join(tmp, "evil.txt")), "zip-slip escaped dest dir"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_zip_size_and_count_caps(qsave):
    tmp = tempfile.mkdtemp(prefix="qsave_zip_")
    try:
        zp = os.path.join(tmp, "big.zip")
        _make_zip(zp, [("a.txt", "x" * 500), ("b.txt", "y" * 500)])
        # size cap
        try:
            qsave._safe_extract_zip(zp, os.path.join(tmp, "o1"), max_bytes=600)
            assert False, "size cap not enforced"
        except ValueError:
            pass
        # file count cap
        try:
            qsave._safe_extract_zip(zp, os.path.join(tmp, "o2"), max_files=1)
            assert False, "file-count cap not enforced"
        except ValueError:
            pass
        # generous caps -> works
        qsave._safe_extract_zip(zp, os.path.join(tmp, "o3"))
        assert _read(os.path.join(tmp, "o3", "a.txt")) == "x" * 500
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_load_config_corrupt_warns_and_recovers(qsave):
    tmp, game, preset = make_env(qsave)
    try:
        # give the preset an on-disk folder with preset.json (as App.__init__ does)
        qsave.write_preset_meta(preset)
        qsave.save_config({"presets": [preset], "settings": {}})
        # now corrupt the config
        with open(qsave.CONFIG_FILE, "w", encoding="utf-8") as f:
            f.write("{ this is not json !!!")
        data, warning = qsave.load_config()
        assert warning, "no warning returned for corrupt config"
        assert len(data["presets"]) == 1, "preset not recovered from QSaves/"
        assert data["presets"][0]["id"] == preset["id"]
        # healthy config -> no warning
        data2, warning2 = qsave.load_config()
        assert warning2 is None, f"unexpected warning: {warning2}"
        assert isinstance(data2, dict) and len(data2["presets"]) == 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_atomic_write_json(qsave):
    tmp = tempfile.mkdtemp(prefix="qsave_atomic_")
    try:
        p = os.path.join(tmp, "sub", "cfg.json")
        qsave.atomic_write_json(p, {"a": 1, "b": [1, 2, 3]})
        with open(p, "r", encoding="utf-8") as f:
            assert json.load(f) == {"a": 1, "b": [1, 2, 3]}
        leftovers = [n for n in os.listdir(os.path.dirname(p)) if n.startswith(".qsave_tmp_")]
        assert not leftovers, f"temp files left behind: {leftovers}"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_log_rotation(qsave):
    tmp = tempfile.mkdtemp(prefix="qsave_log_")
    try:
        _point_at(qsave, tmp)
        old = qsave.LOG_MAX_BYTES
        qsave.LOG_MAX_BYTES = 200
        try:
            for i in range(20):
                qsave.log_to_file(f"line {i} " + "x" * 40)
            assert os.path.exists(qsave.LOG_FILE), "log missing"
            assert os.path.exists(qsave.LOG_FILE + ".1"), "log was not rotated"
            assert os.path.getsize(qsave.LOG_FILE) < 1000, "log grew past rotation point"
        finally:
            qsave.LOG_MAX_BYTES = old
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_suggest_save_dirs_empty_query_noise(qsave):
    tmp = tempfile.mkdtemp(prefix="qsave_scan_")
    try:
        docs = os.path.join(tmp, "Documents")
        _write(os.path.join(docs, "My Games", "Terraria", "players", "x.plr"), "1")
        _write(os.path.join(docs, "random", "notes.txt"), "1")
        _write(os.path.join(docs, "SaveGameStore", "slot1"), "1")
        old_home = os.environ.get("HOME")
        old_xdg = os.environ.pop("XDG_DOCUMENTS_DIR", None)
        os.environ["HOME"] = tmp
        try:
            # typed query still works
            hits, roots = qsave.suggest_save_dirs("terraria")
            assert any("Terraria" in h for h in hits), f"terraria not found: {hits}"
            # empty query: no noise — "random" must not be suggested, but
            # save-flavoured folders may be
            hits, _ = qsave.suggest_save_dirs("")
            assert not any(os.path.basename(h) == "random" for h in hits), \
                f"empty query returned noise: {hits}"
        finally:
            if old_home is not None:
                os.environ["HOME"] = old_home
            if old_xdg is not None:
                os.environ["XDG_DOCUMENTS_DIR"] = old_xdg
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_preset_name_sanitize_collision(qsave):
    # sanitize must never return an empty string or keep path-hostile chars
    for name in ("///", "...", "  ", "a:b\\c"):
        out = qsave.sanitize(name)
        assert out, f"sanitize({name!r}) returned empty"
        assert not any(c in out for c in '/\\:'), f"sanitize({name!r}) kept hostile chars: {out!r}"
    assert qsave.sanitize("  ok name  ") == "ok name"
    # PresetDialog additionally rejects names whose sanitized forms collide,
    # so two presets can never share one folder on disk.
    assert qsave.sanitize("Save: A") == qsave.sanitize("Save? A")


def test_copy_into_staging_is_atomic_on_failure(qsave):
    tmp = tempfile.mkdtemp(prefix="qsave_copy_")
    try:
        src = os.path.join(tmp, "src")
        dst = os.path.join(tmp, "dst")
        _write(os.path.join(src, "a.txt"), "new")
        _write(os.path.join(dst, "b.txt"), "old")
        # make the copy fail mid-way: src contains a broken symlink copied
        # with symlinks=True is fine, so instead point copy_tree at a
        # vanishing source to prove dst survives untouched.
        missing = os.path.join(tmp, "missing")
        try:
            qsave.copy_tree(missing, os.path.join(tmp, "x"))
            assert False, "copy_tree should fail for missing source"
        except Exception:
            pass
        assert not os.path.exists(os.path.join(tmp, "x")), "partial dst left behind"
        # successful merge keeps b.txt, replaces nothing
        qsave.copy_into(src, dst, clean=False)
        assert _read(os.path.join(dst, "a.txt")) == "new"
        assert _read(os.path.join(dst, "b.txt")) == "old"
        # clean mirror drops b.txt
        qsave.copy_into(src, dst, clean=True)
        assert not os.path.exists(os.path.join(dst, "b.txt"))
        # no stray staging dirs
        strays = [n for n in os.listdir(tmp) if n.startswith(".")]
        assert not strays, f"stale staging dirs: {strays}"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    print("Importing qsave.py with tkinter stubs...")
    qsave = _load_qsave()
    print("Running core engine tests:\n")
    check("save/rotate/restore/undo roundtrip", lambda: test_save_rotate_restore_undo(qsave))
    check("merge vs clean restore", lambda: test_merge_vs_clean_restore(qsave))
    check("export zip uses forward slashes", lambda: test_export_zip_arcnames(qsave))
    check("import zip roundtrip + unique shot name", lambda: test_import_zip_roundtrip_and_unique_shot_name(qsave))
    check("zip-slip blocked", lambda: test_zip_slip_blocked(qsave))
    check("zip size/count caps", lambda: test_zip_size_and_count_caps(qsave))
    check("corrupt config warns + recovers presets", lambda: test_load_config_corrupt_warns_and_recovers(qsave))
    check("atomic_write_json", lambda: test_atomic_write_json(qsave))
    check("activity log rotation", lambda: test_log_rotation(qsave))
    check("auto-detect: query + empty-query noise", lambda: test_suggest_save_dirs_empty_query_noise(qsave))
    check("sanitize()", lambda: test_preset_name_sanitize_collision(qsave))
    check("copy_tree/copy_into staging", lambda: test_copy_into_staging_is_atomic_on_failure(qsave))

    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    if FAILED:
        for name, err in FAILED:
            print(f"  - {name}: {err}")
        sys.exit(1)


if __name__ == "__main__":
    main()
