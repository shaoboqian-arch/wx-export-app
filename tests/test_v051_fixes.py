# -*- coding: utf-8 -*-
"""V0.5.1 修复回归单测：paths 双 dirname、非默认子目录账号探测、--cli --status。"""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.dirname(HERE)
SRC = os.path.join(APP, "src")
CORE = os.path.join(SRC, "core")
if SRC not in sys.path:
    sys.path.insert(0, SRC)
if CORE not in sys.path:
    sys.path.insert(0, CORE)


def _load_core(name):
    spec = importlib.util.spec_from_file_location(f"core_{name}_test", os.path.join(CORE, f"{name}.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class V051Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="wx17-v051-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_paths_account_root_single_dirname(self):
        paths = _load_core("paths")
        acct = os.path.join(self.tmp, "CustomData", "xwechat_files", "demo_acct")
        db_dir = os.path.join(acct, "db_storage")
        os.makedirs(db_dir, exist_ok=True)
        cfg = os.path.join(self.tmp, "config.json")
        orig_cfg = paths.CONFIG
        orig_home = paths.HOME
        orig_env = os.environ.pop("WV_FAV_ROOT", None)
        try:
            with open(cfg, "w", encoding="utf-8") as f:
                json.dump({"db_dir": db_dir}, f, ensure_ascii=False)
            paths.CONFIG = cfg
            paths.HOME = os.path.join(self.tmp, "empty_home")
            got = paths.account_root()
            self.assertEqual(os.path.normpath(got), os.path.normpath(acct))

            # 直接记账号目录也兼容
            with open(cfg, "w", encoding="utf-8") as f:
                json.dump({"db_dir": acct}, f, ensure_ascii=False)
            got2 = paths.account_root()
            self.assertEqual(os.path.normpath(got2), os.path.normpath(acct))
        finally:
            paths.CONFIG = orig_cfg
            paths.HOME = orig_home
            if orig_env is not None:
                os.environ["WV_FAV_ROOT"] = orig_env

    def test_wxkeys_candidate_roots_nested_drive_dir(self):
        wxkeys = _load_core("wxkeys")
        fake_drv = os.path.join(self.tmp, "fake_drv")
        acct = os.path.join(fake_drv, "CustomData", "xwechat_files", "demo_acct")
        fav_dir = os.path.join(acct, "db_storage", "favorite")
        os.makedirs(fav_dir, exist_ok=True)
        with open(os.path.join(fav_dir, "favorite.db"), "wb") as f:
            f.write(b"fake")
        orig_cfg = wxkeys.CONFIG
        orig_home = wxkeys.HOME
        orig_env = os.environ.pop("WV_FAV_ROOT", None)
        try:
            wxkeys.CONFIG = os.path.join(self.tmp, "missing_config.json")
            wxkeys.HOME = os.path.join(self.tmp, "empty_home")
            hits = wxkeys.candidate_roots(extra_drives=[fake_drv])
            hit_paths = [os.path.normpath(h["path"]) for h in hits]
            self.assertIn(os.path.normpath(acct), hit_paths)
        finally:
            wxkeys.CONFIG = orig_cfg
            wxkeys.HOME = orig_home
            if orig_env is not None:
                os.environ["WV_FAV_ROOT"] = orig_env

    def test_cli_status_returns_valid_json(self):
        r = subprocess.run(
            [sys.executable, os.path.join(SRC, "app.py"), "--cli", "--status"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout)
        self.assertTrue(data.get("ok"))
        for key in ("ready", "db_keys", "image_key"):
            self.assertIn(key, data)


if __name__ == "__main__":
    unittest.main()
