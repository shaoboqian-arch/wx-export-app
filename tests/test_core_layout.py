# -*- coding: utf-8 -*-
"""engine 薄门面布局、符号完整性、monkeypatch 穿透与 PyInstaller AST 静态可达守卫。

纯离线：只读源码与 build/wxexport.spec 的 AST，不执行 PyInstaller、不打包、不读真实微信数据。
"""
from __future__ import annotations

import ast
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import common  # noqa: E402
import engine  # noqa: E402
from engine_pkg import base as engine_base  # noqa: E402

ENGINE_PKG_DIR = SRC / "engine_pkg"
SPEC_PATH = ROOT / "build" / "wxexport.spec"

ENGINE_SUBMODULES = (
    "base.py", "chat.py", "chat_export.py", "query.py",
    "state.py", "export_ops.py", "retry_ops.py",
)

# 拆分前 engine.py 内定义的 51 个常量/类/函数（由 AST 提取核对）
ENGINE_DEFINED_NAMES = (
    "CHAT_DIR", "EngineError", "REASONS", "RETRY_STATE",
    "_INVISIBLE", "_abs_in_batch", "_census_types", "_chat_indices",
    "_chat_manifest_items", "_chat_rows", "_date", "_export_chat_records",
    "_find_pack_html", "_hide_file", "_iso", "_items_from_report",
    "_keys_state", "_kinds", "_load", "_pack_title",
    "_pending_lids", "_query_text_links", "_range", "_read_state_table",
    "_rel_in_batch", "_resolve_root", "_self_of", "_setup",
    "_unhide_file", "_unique_batch", "_upgrade_chat_subitem", "_visible",
    "_write_sidecars", "_wxkeys", "candidate_roots", "capture_image_key",
    "export", "image_sample_count", "preflight", "probe_env",
    "read_batch_manifest", "read_batch_rows", "read_retry_state", "retry_missing",
    "safe_call", "set_account_root", "set_image_key_manual", "setup_db_keys",
    "status", "version", "write_retry_state",
)

# 原 engine.py 顶层 import 引入的模块级名字，也必须原位可见
ENGINE_MODULE_ATTRS = (
    "argparse", "contextlib", "csv", "ctypes", "dt", "glob", "io", "json", "os",
    "re", "shutil", "sys", "traceback", "el", "cr", "report_html", "report_md",
    "sa", "core_dir", "DEFAULT_KINDS", "VERSION", "ensure_vendor",
)


def _top_level_from_imports(path: Path, prefix: str) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.level == 0 and (node.module or "").startswith(prefix):
            for alias in node.names:
                names.add(alias.name)
    return names


def _local_module_index() -> dict[str, Path]:
    idx: dict[str, Path] = {}
    for py in SRC.glob("*.py"):
        idx[py.stem] = py
    if ENGINE_PKG_DIR.is_dir():
        for py in ENGINE_PKG_DIR.glob("*.py"):
            key = "engine_pkg" if py.stem == "__init__" else f"engine_pkg.{py.stem}"
            idx[key] = py
    return idx


def _candidate_prefixes(dotted: str) -> list[str]:
    if not dotted:
        return []
    parts = dotted.split(".")
    return [".".join(parts[:i]) for i in range(len(parts), 0, -1)]


def _bfs_local_modules(idx: dict[str, Path], seeds: list[str]) -> set[str]:
    queue: list[str] = list(seeds)
    seen: set[str] = set()
    while queue:
        mod = queue.pop(0)
        if mod in seen:
            continue
        seen.add(mod)
        if "." in mod:
            queue.append(mod.split(".", 1)[0])
        path = idx.get(mod)
        if path is None or not path.is_file():
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    for cand in _candidate_prefixes(a.name):
                        if cand in idx:
                            queue.append(cand)
                            break
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    continue
                base = node.module or ""
                for cand in _candidate_prefixes(base):
                    if cand in idx:
                        queue.append(cand)
                        break
                for a in node.names:
                    sub = f"{base}.{a.name}" if base else a.name
                    if sub in idx:
                        queue.append(sub)
    return seen


class CoreFacadeLayoutTests(unittest.TestCase):
    def test_facade_is_thin_and_marked(self):
        path = SRC / "engine.py"
        text = path.read_text(encoding="utf-8")
        lines = text.splitlines()
        self.assertLessEqual(len(lines), 250, f"engine.py 薄门面膨胀到 {len(lines)} 行（上限 250）")
        self.assertIn("_ENGINE_FACADE", text)
        tree = ast.parse(text)
        for node in tree.body:
            self.assertNotIn(type(node).__name__, ("FunctionDef", "AsyncFunctionDef", "ClassDef", "If", "Try", "For", "While"),
                             f"engine.py 顶层出现非薄门面结构 {type(node).__name__}")

    def test_subpackage_modules_exist_and_within_400_lines(self):
        self.assertTrue((ENGINE_PKG_DIR / "__init__.py").is_file())
        self.assertGreaterEqual(len(ENGINE_SUBMODULES), 5)
        self.assertLessEqual(len(ENGINE_SUBMODULES), 7)
        for name in ENGINE_SUBMODULES:
            p = ENGINE_PKG_DIR / name
            self.assertTrue(p.is_file(), f"缺少 engine_pkg/{name}")
            n_lines = len(p.read_text(encoding="utf-8").splitlines())
            self.assertLessEqual(n_lines, 400, f"engine_pkg/{name} 行数 {n_lines} 超上限 400")

    def test_top_level_static_from_imports_cover_all_defined_symbols(self):
        eng_static = _top_level_from_imports(SRC / "engine.py", "engine_pkg.")
        self.assertEqual(set(ENGINE_DEFINED_NAMES) - eng_static, set())

    def test_no_dynamic_import_hiding_in_facade_or_submodules(self):
        files = [SRC / "engine.py"] + list(ENGINE_PKG_DIR.glob("*.py"))
        for path in files:
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    self.assertFalse(any(a.name == "importlib" or a.name.startswith("importlib.") for a in node.names),
                                     f"{path.name} 使用 importlib")
                if isinstance(node, ast.ImportFrom) and node.module:
                    self.assertFalse(node.module.startswith("importlib"), f"{path.name} 使用 importlib")
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    self.assertNotIn(node.func.id, ("__import__", "import_module", "eval", "exec"),
                                     f"{path.name} 使用动态执行 {node.func.id}")

    def test_public_and_private_symbol_surface_complete(self):
        for name in ENGINE_DEFINED_NAMES + ENGINE_MODULE_ATTRS:
            self.assertTrue(hasattr(engine, name), f"engine 门面缺少符号 {name}")
        self.assertEqual(len(ENGINE_DEFINED_NAMES), 51)
        self.assertEqual(engine.CHAT_DIR, "聊天记录")
        self.assertEqual(engine.RETRY_STATE, "_补导状态.json")
        self.assertEqual(engine.VERSION, common.VERSION)
        self.assertTrue(issubclass(engine.EngineError, Exception))
        # 门面 re-export 的对象与各归属子模块内定义的是同一对象
        owners = {
            "base": ["EngineError", "_load", "_date", "_range", "_keys_state", "_resolve_root",
                     "_setup", "_kinds", "version", "safe_call", "_wxkeys", "candidate_roots",
                     "probe_env", "setup_db_keys", "capture_image_key", "image_sample_count",
                     "set_account_root", "set_image_key_manual"],
            "chat": ["CHAT_DIR", "_INVISIBLE", "_visible", "_self_of", "_pack_title", "_iso",
                     "_chat_rows", "_chat_indices", "_chat_manifest_items", "_find_pack_html",
                     "_upgrade_chat_subitem"],
            "chat_export": ["_export_chat_records"],
            "query": ["_query_text_links", "_census_types", "status", "preflight"],
            "state": ["_unique_batch", "REASONS", "RETRY_STATE", "_hide_file", "_unhide_file",
                      "_rel_in_batch", "_abs_in_batch", "write_retry_state", "read_retry_state",
                      "_read_state_table", "read_batch_rows", "read_batch_manifest", "_pending_lids",
                      "_items_from_report", "_write_sidecars"],
            "export_ops": ["export"],
            "retry_ops": ["retry_missing"],
        }
        flat = [n for names in owners.values() for n in names]
        self.assertEqual(sorted(flat), sorted(ENGINE_DEFINED_NAMES))
        for mod_stem, names in owners.items():
            mod = __import__(f"engine_pkg.{mod_stem}", fromlist=["*"])
            for name in names:
                self.assertIs(getattr(engine, name), getattr(mod, name))

    def test_facade_backref_and_monkeypatch_pierce(self):
        self.assertIs(engine_base._facade(), engine)
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(engine, "RETRY_STATE", "_pierced.json"):
            engine.write_retry_state(td, frm="2026-01-01", to="2026-01-01",
                                     kinds="image", include_text_links=False, pending_lids=[5])
            self.assertTrue((Path(td) / "_pierced.json").is_file())
            self.assertEqual(engine.read_retry_state(td)["pending_lids"], [5])

    def test_static_import_graph_from_app_and_web_ui_reaches_all_submodules(self):
        idx = _local_module_index()
        seen = _bfs_local_modules(idx, ["app", "web_ui"])
        self.assertIn("engine", seen)
        expected = {"engine_pkg", *(f"engine_pkg.{Path(n).stem}" for n in ENGINE_SUBMODULES)}
        missing = sorted(expected - seen)
        self.assertEqual(missing, [], f"app/web_ui 静态导入图不可达子模块：{missing}")

    def test_pyinstaller_spec_ast_static_trace_reaches_all_submodules(self):
        if not SPEC_PATH.is_file():
            self.skipTest("build/wxexport.spec 由本地构建生成且未入 Git，干净克隆下仅跑纯源码 AST 守卫")
        spec_tree = ast.parse(SPEC_PATH.read_text(encoding="utf-8"))
        analysis_calls = [n for n in ast.walk(spec_tree)
                          if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "Analysis"]
        self.assertEqual(len(analysis_calls), 1, "spec 中应恰有 1 个 Analysis 调用")
        call = analysis_calls[0]
        kw = {k.arg: ast.literal_eval(k.value) for k in call.keywords if k.arg in ("pathex", "hiddenimports")}
        pathex = kw.get("pathex") or []
        hiddenimports = kw.get("hiddenimports") or []
        self.assertIn("web_ui", hiddenimports, "spec hiddenimports 不应丢 web_ui")
        src_abs = str(SRC.resolve())
        self.assertTrue(any(Path(p).resolve() == Path(src_abs) for p in pathex),
                        f"spec pathex 未包含 src：{pathex}")

        idx = _local_module_index()
        entry = ast.literal_eval(call.args[0])[0]
        self.assertEqual(Path(entry).name, "app.py")

        seeds = ["app"] + [h for h in hiddenimports if h in idx]
        seen = _bfs_local_modules(idx, seeds)
        self.assertIn("engine", seen)
        self.assertIn("web_ui", seen)
        expected = {"engine_pkg", *(f"engine_pkg.{Path(n).stem}" for n in ENGINE_SUBMODULES)}
        missing = sorted(expected - seen)
        self.assertEqual(missing, [], f"PyInstaller 静态导入图不可达子模块：{missing}")


if __name__ == "__main__":
    unittest.main()
