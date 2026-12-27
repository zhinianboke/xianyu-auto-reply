"""构建机上暂存 Windows 离线安装所需资源，不读取本机业务数据。"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

TAURI_ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = TAURI_ROOT.parents[1]
SERVICES = ("backend-web", "websocket", "scheduler")
PYTHON_VERSION = "3.12.10"
PYTHON_ARCHIVE = f"python-{PYTHON_VERSION}-embed-amd64.zip"
PYTHON_URL = f"https://www.python.org/ftp/python/{PYTHON_VERSION}/{PYTHON_ARCHIVE}"


def run(*args: str | Path, env: dict[str, str] | None = None) -> None:
    """执行准备命令并在失败时停止，改动不进入正式资源目录。"""
    subprocess.run(args, cwd=PROJECT_ROOT, env=env, check=True)


def prepare_python(stage: Path) -> Path:
    """下载并展开官方嵌入式 Python，将解释器和所有原生模块放在资源根目录。"""
    with tempfile.TemporaryFile() as archive_file:
        with urllib.request.urlopen(PYTHON_URL, timeout=60) as response:
            shutil.copyfileobj(response, archive_file)
        with zipfile.ZipFile(archive_file) as archive:
            archive.extractall(stage)
    path_file = stage / "python312._pth"
    path_file.write_text("python312.zip\n.\npython_packages\nimport site\n", encoding="ascii")
    for name in ("python.exe", "python312.dll", "python312.zip", "_sqlite3.pyd", "_ssl.pyd"):
        if not (stage / name).is_file():
            raise RuntimeError(f"嵌入式 Python 缺少 {name}")
    return stage / "python.exe"


def prepare_packages(stage: Path) -> None:
    """解析三份 pyproject 的依赖并安装到同一目录，避免服务同名 app 包相互覆盖。"""
    dependencies = dict.fromkeys(
        dependency
        for service in SERVICES
        for dependency in tomllib.loads(
            (PROJECT_ROOT / service / "pyproject.toml").read_text(encoding="utf-8")
        )["project"]["dependencies"]
    )
    with tempfile.NamedTemporaryFile("w", suffix=".txt", encoding="utf-8", delete=False) as requirements:
        requirements.write("\n".join(dependencies) + "\n")
    try:
        run(
            sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
            # Prevent unrelated globally installed distributions from affecting the
            # resolver for this fresh embedded-runtime target directory.
            "--ignore-installed", "--no-compile", "--target", stage / "python_packages",
            "-r", requirements.name,
        )
    finally:
        Path(requirements.name).unlink()


def copy_project_resources(stage: Path) -> None:
    """复制发布白名单源码与静态素材，不依赖 Git，也不复制运行态数据。"""
    excluded_parts = {
        ".git", ".venv", "__pycache__", "browser_data", "data", "logs",
        "test", "tests", "uploads", "venv",
    }
    source_roots = [
        PROJECT_ROOT / "common",
        *(PROJECT_ROOT / service / "app" for service in SERVICES),
    ]
    candidates: set[Path] = {
        PROJECT_ROOT / service / filename
        for service in SERVICES
        for filename in ("main.py", "_bootstrap.py")
    }
    for source_root in source_roots:
        if not source_root.is_dir():
            raise RuntimeError(f"缺少源码目录：{source_root.relative_to(PROJECT_ROOT)}")
        for source in source_root.rglob("*"):
            relative = PurePosixPath(source.relative_to(PROJECT_ROOT).as_posix())
            if excluded_parts.intersection(relative.parts[:-1]):
                continue
            if source.is_file() and source.suffix.lower() == ".py":
                candidates.add(source)
    human_trails = PROJECT_ROOT / "common" / "services" / "captcha" / "human_trails"
    if human_trails.is_dir():
        candidates.update(
            source for source in human_trails.rglob("*.json")
            if not excluded_parts.intersection(
                PurePosixPath(source.relative_to(PROJECT_ROOT).as_posix()).parts[:-1]
            )
        )
    qrcode_root = PROJECT_ROOT / "backend-web" / "static" / "qrcode"
    if qrcode_root.is_dir():
        candidates.update(
            source for source in qrcode_root.rglob("*")
            if source.is_file() and source.suffix.lower() in {".jpg", ".png"}
        )

    for source in sorted(candidates, key=lambda item: item.as_posix()):
        path = PurePosixPath(source.relative_to(PROJECT_ROOT).as_posix())
        is_qrcode = path.parts[:3] == ("backend-web", "static", "qrcode")
        destination = (
            stage.joinpath("default_static", *path.parts[2:])
            if is_qrcode
            else stage.joinpath(*path.parts)
        )
        if not source.is_file():
            continue
        if source.resolve() != source:
            raise RuntimeError(f"资源文件使用了符号链接或目录重解析点：{path}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
    for service in SERVICES:
        for filename in ("main.py", "_bootstrap.py"):
            entry_point = PurePosixPath(service, filename)
            if not stage.joinpath(*entry_point.parts).is_file():
                raise RuntimeError(f"缺少服务入口 {entry_point}")
    if not (stage / "common" / "__init__.py").is_file() or not (stage / "default_static" / "qrcode").is_dir():
        raise RuntimeError("缺少公共模块或默认静态资源")


def prepare_browser(stage: Path, python: Path) -> None:
    """通过内置 Python 安装 Chromium 到暂存目录，并验证本地浏览器和依赖可加载。"""
    env = {
        **os.environ,
        "PLAYWRIGHT_BROWSERS_PATH": str(stage / "ms-playwright"),
        "PYTHONIOENCODING": "utf-8",
    }
    run(python, "-B", "-m", "playwright", "install", "chromium", env=env)
    run(
        python, "-B", "-c",
        "import json, sqlite3, ssl, asyncmy, aiosqlite, redis, fastapi, sqlalchemy, cv2, pandas;"
        "from pathlib import Path;"
        "from playwright.sync_api import sync_playwright;"
        "exec('with sync_playwright() as p:\\n assert Path(p.chromium.executable_path).is_file()');"
        "assert sqlite3.connect(':memory:').execute('SELECT 1').fetchone() == (1,);"
        "print('embedded-runtime-ok')",
        env=env,
    )


def main() -> None:
    """先在独立目录验证资源，验证成功后再替换构建专用暂存目录。"""
    if sys.platform != "win32" or sys.version_info[:2] != (3, 12) or sys.maxsize <= 2**32:
        raise RuntimeError("构建机需要使用 Windows x64 Python 3.12。")
    resources = TAURI_ROOT / "resources"
    if resources.resolve() != resources or resources.is_symlink():
        raise RuntimeError("资源暂存目录不是项目内有效目录。")
    with tempfile.TemporaryDirectory(prefix=".offline_build_", dir=TAURI_ROOT) as work:
        stage = Path(work) / "resources"
        stage.mkdir()
        python = prepare_python(stage)
        prepare_packages(stage)
        copy_project_resources(stage)
        prepare_browser(stage, python)
        if resources.is_dir():
            resources.replace(Path(work) / "old_resources")
        stage.replace(resources)
    print(f"桌面端离线运行资源已暂存：{resources}")


if __name__ == "__main__":
    main()
