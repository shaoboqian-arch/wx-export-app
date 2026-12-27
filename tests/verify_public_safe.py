# -*- coding: utf-8 -*-
"""公开仓净化门禁：上传前必须全过，否则不许推。

用法：
    python tests/verify_public_safe.py            # 检查当前仓库
    python tests/verify_public_safe.py --require-artifacts   # 发版前：dist/ 必须有当前版本成品包
    python tests/verify_public_safe.py --ci       # CI 干净克隆：跳过依赖本机未入库文件的两项
    SKIP_PUBLIC_CHECK=1 git push                  # 明知故犯时绕过本地 pre-push 钩子

检查项（任一 FAIL 退出码 1）：
  1. 本机敏感词名单        tests/public_safe.local.txt（不进 Git）；缺文件或为空则不通过
  2. 真实 wxid              wxid_ 后面 12 位以上（测试里的合成样例是 8 位以内）
  3. 邮箱                   只放行 GitHub noreply / example.*
  4. 带真实用户名的绝对路径   占位符（尖括号用户名）放行，真实用户名拦
  5. 手机号                 11 位大陆号段
  6. 跟踪清单卫生           验证输出/ 构建产物/__pycache__/dist 二进制不得入 Git
  7. 提交作者邮箱           全部可达提交必须是 noreply
  8. 标签指向               tag 必须落在当前历史内（防孤儿 tag 指回净化前）
  9. 名单文件未被跟踪       public_safe.local.txt 不得出现在 git ls-files
 10. 成品包内容隐私         dist/ 下当前版本 Setup exe / 便携 zip 的字节与 zip 文件白名单
                           （没有成品包时标注 SKIP；--require-artifacts 时缺包即 FAIL）
 11. 对外文案一致           README.md / dist/README.md / 说明模板的版本号与交付文件名一致

只读：不修改任何文件。命中敏感词时只报位置，不打印敏感词原文。
"""
import os
import re
import subprocess
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOCAL_LIST = os.path.join("tests", "public_safe.local.txt")
LOCAL_LIST_PATH = os.path.join(ROOT, LOCAL_LIST)
results = []

# 3. 邮箱白名单（子串匹配）
MAIL_ALLOW = ("users.noreply.github.com", "noreply@", "example.com",
              "example.org", "localhost", "@test")

# 4. 允许出现的路径占位符
PATH_PLACEHOLDERS = {"<用户名>", "<用户>", "<user>", "<name>", "<username>",
                     "用户名", "用户", "你的用户名", "name", "user", "username",
                     "xxx", "*", "…", "..."}

# 绝对路径：单反斜杠、双反斜杠、正斜杠都要认（真实文件里通常是单反斜杠）
PATH_RES = (
    re.compile(r"[A-Za-z]:[\\/]{1,2}Users[\\/]([^\\/\s\"'`]+)"),
    re.compile(r"/(?:Users|home)/([^/\s\"'`]+)"),
)

TEXT_EXT = (".py", ".md", ".json", ".txt", ".csv", ".yml", ".yaml", ".toml",
            ".ini", ".cfg", ".bat", ".ps1", ".sh", ".html", ".js", ".css")


def check(name, ok, detail=""):
    results.append((name, bool(ok)))
    print(("PASS " if ok else "FAIL ") + name + (f"  {detail}" if detail else ""), flush=True)


def git(*args):
    r = subprocess.run(["git"] + list(args), cwd=ROOT, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    return r.stdout


def tracked_files():
    return [p.strip() for p in git("ls-files").splitlines() if p.strip()]


def read_text(path):
    try:
        with open(os.path.join(ROOT, path), "r", encoding="utf-8", errors="strict") as f:
            return f.read()
    except (UnicodeDecodeError, OSError):
        return None


def load_local_secrets():
    if not os.path.isfile(LOCAL_LIST_PATH):
        return None
    terms = []
    with open(LOCAL_LIST_PATH, "r", encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            terms.append(line.lower())
    return terms


def scan_patterns(local_secrets):
    hard, wid, mail, path, phone = [], [], [], [], []
    secrets = local_secrets or []
    for rel in tracked_files():
        if rel.replace("\\", "/") == LOCAL_LIST.replace("\\", "/"):
            continue
        if not rel.lower().endswith(TEXT_EXT):
            continue
        text = read_text(rel)
        if text is None:
            continue
        for i, line in enumerate(text.splitlines(), 1):
            low = line.lower()
            for s in secrets:
                if s and s in low:
                    hard.append(f"{rel}:{i}")
                    break
            for m in re.finditer(r"wxid_[a-z0-9]{12,}", low):
                wid.append(f"{rel}:{i} ({m.group(0)[:6]}…)")
            for m in re.finditer(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", line):
                addr = m.group(0)
                if not any(a in addr for a in MAIL_ALLOW):
                    mail.append(f"{rel}:{i} ({addr})")
            for rx in PATH_RES:
                for m in rx.finditer(line):
                    seg = m.group(1)
                    if seg in PATH_PLACEHOLDERS or seg.startswith(("<", "{", "$", "…")):
                        continue
                    path.append(f"{rel}:{i} (…/{seg})")
            for m in re.finditer(r"(?<![\d.])1[3-9]\d{9}(?![\d.])", line):
                phone.append(f"{rel}:{i}")
    return hard, wid, mail, path, phone


APP_NAME = "微信收藏导出"
# 便携版 zip 只允许这三个文件
PORTABLE_ALLOWED = {f"{APP_NAME}/{APP_NAME}.exe", f"{APP_NAME}/说明.md", f"{APP_NAME}/版本.txt"}
# 成品包字节里额外识别的合成/真实 wxid：后缀 8 位以上即拦（源码文本仍按第 2 项的 12 位口径）
ARTIFACT_WXID_RE = re.compile(r"wxid_[a-z0-9_-]{8,}")


def current_version():
    """读取唯一版本真源 src/common.py 的 VERSION。"""
    m = re.search(r'^VERSION\s*=\s*"([^"]+)"', read_text("src/common.py") or "", re.M)
    return m.group(1) if m else ""


def _decode_views(data):
    """同一段字节按 UTF-8 与 UTF-16LE 两种方式解码，覆盖二进制里的宽字符串。"""
    return (data.decode("utf-8", "ignore"), data.decode("utf-16-le", "ignore"))


def scan_bytes(data, where, secrets):
    """只读字节扫描：本机名单字面量、wxid、带真实用户名的绝对路径。只报位置与类别。"""
    problems = []
    views = list(_decode_views(data))  # 路径匹配区分大小写，与源码文本扫描口径一致
    lows = [v.lower() for v in views]
    for i, s in enumerate(secrets or [], 1):
        if s and any(s in v for v in lows):
            problems.append(f"{where} 命中名单第 {i} 项")
    if any(ARTIFACT_WXID_RE.search(v) for v in lows):
        problems.append(f"{where} 含 wxid")
    for v in views:
        for rx in PATH_RES:
            for m in rx.finditer(v):
                seg = m.group(1)
                if seg in PATH_PLACEHOLDERS or seg.startswith(("<", "{", "$", "…")):
                    continue
                problems.append(f"{where} 含带真实用户名的绝对路径")
                break
    return sorted(set(problems))


def scan_artifacts(local_secrets, version, dist_dir=None, require=False):
    """成品包隐私。返回 (problems, checked, skipped)。

    dist/ 下没有当前版本成品包时：默认 SKIP（skipped=True，不算失败）；
    require=True（--require-artifacts）时缺包记为问题。只存在其中一个包时，扫存在的那个，
    缺的那个在 require 模式下记为问题，否则只提示。
    """
    problems, checked = [], 0
    if not version:
        return ["读不到 src/common.py 的 VERSION"], 0, False
    dist = dist_dir or os.path.join(ROOT, "dist")
    exe = os.path.join(dist, f"{APP_NAME}-Setup-V{version}.exe")
    zpath = os.path.join(dist, f"{APP_NAME}-V{version}-便携版.zip")
    has_exe, has_zip = os.path.isfile(exe), os.path.isfile(zpath)
    if not has_exe and not has_zip:
        if require:
            return [f"dist/ 下没有 V{version} 的 Setup exe 与便携版 zip（--require-artifacts）"], 0, False
        return [], 0, True
    secrets = local_secrets or []

    if has_exe:
        with open(exe, "rb") as f:
            problems += scan_bytes(f.read(), "Setup exe", secrets)
        checked += 1
    elif require:
        problems.append(f"缺少 V{version} Setup exe（--require-artifacts）")

    if has_zip:
        try:
            with zipfile.ZipFile(zpath) as z:
                names = z.namelist()
                extra = sorted(set(names) - PORTABLE_ALLOWED)
                if extra:
                    problems.append(f"便携版夹带了 {len(extra)} 个非预期文件")
                missing = sorted(PORTABLE_ALLOWED - set(names))
                if missing:
                    problems.append(f"便携版缺少 {len(missing)} 个应有文件")
                for name in names:
                    problems += scan_bytes(name.encode("utf-8"), "便携版文件名", secrets)
                    problems += scan_bytes(z.read(name), f"便携版 {name}" if name in PORTABLE_ALLOWED
                                           else "便携版非预期文件", secrets)
                    checked += 1
        except (zipfile.BadZipFile, OSError) as exc:
            problems.append(f"便携版 zip 无法读取（{type(exc).__name__}）")
        checked += 1
    elif require:
        problems.append(f"缺少 V{version} 便携版 zip（--require-artifacts）")
    return problems, checked, False


def scan_public_copy(version):
    """对外文案：README.md / dist/README.md / 说明模板的版本号与交付文件名须与 VERSION 一致。"""
    problems = []
    if not version:
        return ["读不到 VERSION"]
    checks = {
        "README.md": (f"version-V{version}-", f"当前版本是 **V{version}**"),
        "dist/README.md": (f"# {APP_NAME} V{version}",
                           f"{APP_NAME}-Setup-V{version}.exe",
                           f"{APP_NAME}-V{version}-便携版.zip"),
        "build/README.template.md": ("V{VERSION}", "{SETUP_EXE}", "{PORTABLE_ZIP}"),
    }
    for rel, needles in checks.items():
        text = read_text(rel)
        if text is None:
            problems.append(f"{rel} 缺失或不是 UTF-8 文本")
            continue
        for n in needles:
            if n not in text:
                problems.append(f"{rel} 缺 {n}")
    # 对外文档里不得出现其它版本号的交付文件名
    for rel in ("README.md", "dist/README.md"):
        text = read_text(rel) or ""
        for m in re.finditer(rf"{APP_NAME}-(?:Setup-V|V)(\d+\.\d+\.\d+)(?:-便携版)?", text):
            if m.group(1) != version:
                problems.append(f"{rel} 交付文件名版本 V{m.group(1)} 与 V{version} 不一致")
    return problems


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    require_artifacts = "--require-artifacts" in argv
    ci_mode = "--ci" in argv
    unknown = [a for a in argv if a not in ("--require-artifacts", "--ci")]
    if unknown or (require_artifacts and ci_mode):
        print("用法：python tests/verify_public_safe.py [--require-artifacts | --ci]")
        return 2
    files = tracked_files()
    if ci_mode:
        # 干净克隆里没有未入库的本机名单，也没有本地 dist 成品包：
        # 这两处跳过，其余全部按本机模式同样严格校验。
        local_secrets = None
        print("SKIP 已配置本机敏感词名单  （--ci：干净克隆没有未入库的 "
              f"{LOCAL_LIST}，跳过名单配置与名单字面量两项）", flush=True)
    else:
        local_secrets = load_local_secrets()
        if local_secrets is None:
            check("已配置本机敏感词名单", False, f"缺少 {LOCAL_LIST}（可复制 tests/public_safe.local.example.txt）")
        elif not local_secrets:
            check("已配置本机敏感词名单", False, f"{LOCAL_LIST} 是空的，请写入要拦截的字面量")
        else:
            check("已配置本机敏感词名单", True, f"{len(local_secrets)} 条（名单本身不进 Git）")

    hard, wid, mail, path, phone = scan_patterns(local_secrets)

    if not ci_mode:
        check("仓库里没有本机名单中的字面量", not hard, f"{len(hard)} 处 · {hard[:3]}")
    check("没有真实 wxid", not wid, f"{len(wid)} 处 · {wid[:3]}")
    check("没有非白名单邮箱", not mail, f"{len(mail)} 处 · {mail[:3]}")
    check("没有带真实用户名的绝对路径", not path, f"{len(path)} 处 · {path[:3]}")
    check("没有手机号", not phone, f"{len(phone)} 处 · {phone[:3]}")

    bad_tracked = [f for f in files
                   if f.startswith("验证输出/") or f.startswith("build/pyi-dist/")
                   or "__pycache__" in f or f.endswith(".pyc")
                   or (f.startswith("dist/") and f.lower().endswith((".exe", ".zip")))]
    check("构建产物与验证输出未被跟踪", not bad_tracked,
          f"{len(bad_tracked)} 个 · {bad_tracked[:3]}")

    tracked_local = [f for f in files if f.replace("\\", "/") == LOCAL_LIST.replace("\\", "/")]
    check("本机敏感词名单未被跟踪", not tracked_local,
          ("请从暂存区撤出 " + LOCAL_LIST) if tracked_local else "")

    commits = [l for l in git("log", "--format=%h %ae %ce", "HEAD").splitlines() if l.strip()]
    bad_mail = [c for c in commits
                if not all("@users.noreply.github.com" in part
                           for part in c.split()[1:])]
    check("所有提交作者都是 GitHub noreply", not bad_mail,
          f"{len(bad_mail)} 个 · {bad_mail[:3]}")

    tags = [t for t in git("tag", "-l").splitlines() if t.strip()]
    orphan = []
    for t in tags:
        r = subprocess.run(["git", "merge-base", "--is-ancestor", t, "HEAD"], cwd=ROOT)
        if r.returncode != 0:
            orphan.append(t)
    check("所有标签都在当前历史内", not orphan, f"孤儿 tag {orphan}")

    ver = current_version()
    if ci_mode:
        art, scanned, skipped = [], 0, True
        print("SKIP 成品包内容隐私  （--ci：干净克隆不携带本地 dist 成品包，跳过本机成品扫描）",
              flush=True)
    else:
        art, scanned, skipped = scan_artifacts(local_secrets, ver, require=require_artifacts)
        if skipped:
            print(f"SKIP 成品包内容隐私  dist/ 下没有 V{ver} 的 Setup exe 与便携版 zip，未扫描"
                  "（发版前请加 --require-artifacts 强制检查）", flush=True)
        else:
            check("成品包与便携版没有夹带本机信息", not art, f"V{ver} · 扫描 {scanned} 处 · {art[:3]}")
    copy = scan_public_copy(ver)
    check("对外材料版本号与交付文件名一致", not copy, f"V{ver} · {len(copy)} 处 · {copy[:3]}")

    failed = [n for n, ok in results if not ok]
    print(f"\n合计 {len(results)} 项 · 失败 {len(failed)} · 跟踪文件 {len(files)} 个")
    if failed:
        print("→ 未通过，禁止上传。修完再跑一次。")
        return 1
    print("→ 通过：可以上传。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
