#!/usr/bin/env python3
"""ACF Git 提交门禁 —— 唯一合法提交入口 + git hook 校验实现。

提交必须经过本脚本：
    python scripts/git_gate.py commit -m "fix(wash): 修复短音频洗音产出空片段"

直接执行 git commit 会被 commit-msg 钩子拒绝（缺少 ACF_GATE_ENTRY 标记）。
钩子安装：python scripts/git_gate.py install

检查失败一律返回非零，绝不"为了亮绿灯"放行；脚本不做任何自动改写源码的操作。
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GIT_DIR = Path(
    subprocess.check_output(
        ["git", "-C", str(ROOT), "rev-parse", "--absolute-git-dir"], text=True
    ).strip()
)
HOOK_DIR = GIT_DIR / "hooks"

TYPES = {
    "feat", "fix", "docs", "style", "refactor", "perf",
    "test", "build", "ci", "chore", "revert",
}
MSG_RE = re.compile(
    r"^(feat|fix|docs|style|refactor|perf|test|build|ci|chore|revert)"
    r"(\([^)]+\))?!?: (.+)$"
)
BANNED_MSG = ("update", "fix bug", "修改", "优化", "调整", "完善", "提交代码", "修复已知问题")
SENSITIVE_RE = re.compile(
    r"(^|/)(secret\.py|\.env|credentials|.*token.*|.*\.pem|.*\.key|licenses_.*\.csv)$",
    re.I,
)
ABS_PATH_RE = re.compile(r"[A-Za-z]:\\Users\\|[A-Za-z]:/Users/|/home/[A-Za-z0-9_-]+/")
CONFLICT_RE = re.compile(r"^(<<<<<<< |=======$|>>>>>>> )", re.M)


def git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(ROOT), *args],
        text=True, encoding="utf-8", errors="replace",
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )


def fail(msg: str) -> int:
    print(f"[门禁] 拒绝提交：{msg}", file=sys.stderr)
    return 1


def staged_files() -> list[str]:
    out = git("diff", "--cached", "--name-only", "--diff-filter=ACMR")
    return [line for line in out.stdout.splitlines() if line.strip()]


def check_staged() -> int:
    files = staged_files()
    if not files:
        return fail("暂存区为空，禁止空提交")

    problems: list[str] = []

    for f in files:
        if SENSITIVE_RE.search(f) or f.lower().endswith(".csv"):
            problems.append(f"敏感文件被暂存：{f}（密钥/凭证/发放记录不得入库）")

    diff = git("diff", "--cached", "--unified=0")
    added_lines = [
        line[1:] for line in diff.stdout.splitlines()
        if line.startswith("+") and not line.startswith("+++")
    ]
    for line in added_lines:
        if ABS_PATH_RE.search(line):
            problems.append(f"新增内容含本机绝对路径：{line.strip()[:120]}")
            break
    if CONFLICT_RE.search("\n".join(added_lines)):
        problems.append("新增内容残留 Git 冲突标记")

    for f in files:
        if not f.endswith(".py"):
            continue
        blob = git("show", f":{f}")
        if blob.returncode != 0:
            problems.append(f"无法读取暂存文件：{f}")
            continue
        try:
            compile(blob.stdout, f, "exec")
        except SyntaxError as exc:
            problems.append(f"暂存语法错误 {f}:{exc.lineno}: {exc.msg}")

    for f in files:
        full = ROOT / f
        if full.is_file() and full.stat().st_size > 5 * 1024 * 1024:
            problems.append(f"单文件超过 5MB：{f}")

    if problems:
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        return fail(f"共 {len(problems)} 项不合规")
    print(f"[门禁] 暂存区检查通过：{len(files)} 个文件")
    return 0


def check_msg(path: str) -> int:
    raw = Path(path).read_text(encoding="utf-8", errors="replace") if path else ""
    subject = next((l for l in raw.splitlines() if l.strip()), "")
    m = MSG_RE.match(subject)
    if not m:
        return fail(f"提交信息格式错误：{subject!r}\n"
                    "    正确格式：type(scope): subject，type 必须是白名单之一")

    typ, _, body = m.groups()
    if typ not in TYPES:
        return fail(f"type {typ!r} 不在白名单：{', '.join(sorted(TYPES))}")
    if len(body) > 50 or len(re.findall(r"[一-鿿]", body)) > 25:
        return fail(f"subject 超长（≤50 字符 / 中文 ≤25 字）：{body!r}")
    if body[-1] in "。！？.!?,，;；":
        return fail(f"subject 结尾不得带标点：{body!r}")
    if body.endswith("了"):
        return fail(f"subject 不得用过去时态'了'：{body!r}")
    low = body.lower()
    for word in BANNED_MSG:
        if low == word or low.startswith(word):
            return fail(f"subject 为零信息量写法：{body!r}")

    branch = git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    if branch in ("main", "master") and re.search(r"\bwip\b", low):
        return fail(f"{branch} 分支的提交信息禁止 wip")

    if os.environ.get("ACF_GATE_ENTRY") != "1":
        return fail("禁止直接 git commit，请改用：python scripts/git_gate.py commit -m \"...\"")

    print(f"[门禁] 提交信息检查通过：{subject}")
    return 0


def install_hooks() -> int:
    HOOK_DIR.mkdir(parents=True, exist_ok=True)
    py = sys.executable.replace("\\", "/")
    scripts = {
        "pre-commit": (
            "#!/bin/sh\n"
            "# ACF 提交门禁 —— 由 scripts/git_gate.py install 生成，勿手改\n"
            f'exec "{py}" "$(git rev-parse --show-toplevel)/scripts/git_gate.py" check-staged\n'
        ),
        "commit-msg": (
            "#!/bin/sh\n"
            "# ACF 提交门禁 —— 由 scripts/git_gate.py install 生成，勿手改\n"
            f'exec "{py}" "$(git rev-parse --show-toplevel)/scripts/git_gate.py" check-msg "$1"\n'
        ),
    }
    for name, content in scripts.items():
        p = HOOK_DIR / name
        p.write_text(content, encoding="utf-8")
        print(f"[门禁] 已安装 {p}")
    print("[门禁] 安装完成。此后所有提交必须走 python scripts/git_gate.py commit -m \"...\"")
    return 0


def cmd_commit(message: str) -> int:
    if not message:
        return fail("必须用 -m 提供提交信息")
    # 标记"已走门禁入口"，供 check_msg 与 commit-msg 钩子识别
    os.environ["ACF_GATE_ENTRY"] = "1"
    rc = check_staged()
    if rc:
        return rc
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False, suffix=".txt") as fh:
        fh.write(message + "\n")
        name = fh.name
    try:
        rc = check_msg(name)
        if rc:
            return rc
    finally:
        os.unlink(name)
    env = dict(os.environ, ACF_GATE_ENTRY="1")
    result = subprocess.run(
        ["git", "-C", str(ROOT), "commit", "-m", message], env=env
    )
    return result.returncode


def main() -> int:
    args = sys.argv[1:]
    if not args:
        print(__doc__)
        return 0
    if args[0] == "install":
        return install_hooks()
    if args[0] == "check-staged":
        return check_staged()
    if args[0] == "check-msg":
        return check_msg(args[1] if len(args) > 1 else "")
    if args[0] == "commit":
        if "-m" not in args:
            return fail("用法：python scripts/git_gate.py commit -m \"type(scope): subject\"")
        idx = args.index("-m")
        if idx + 1 >= len(args):
            return fail("-m 后缺少提交信息")
        return cmd_commit(args[idx + 1])
    return fail(f"未知子命令：{args[0]}")


if __name__ == "__main__":
    sys.exit(main())
