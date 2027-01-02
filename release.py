"""在本地构建两种 PEA 附件，确认版本后才可单独调用发布命令。"""

import argparse
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import update_release
from archive_core.schema import LIB_VERSION


ROOT = Path(__file__).resolve().parent


def run(command, **kwargs):
    result = subprocess.run(command, cwd=ROOT, check=False, **kwargs)
    if result.returncode:
        raise RuntimeError(f"命令失败（{result.returncode}）：{' '.join(map(str, command))}")
    return result.stdout


def build_desktop():
    cargo = os.environ.get("PEA_CARGO", "cargo")
    run([cargo, "build", "--locked", "--release", "--manifest-path", "desktop/Cargo.toml"])
    source = ROOT / "desktop" / "target" / "release" / "pea-desktop.exe"
    if not source.is_file():
        raise RuntimeError(f"桌面构建完成但找不到 {source}")
    target = ROOT / update_release.DESKTOP_BINARY
    shutil.copyfile(source, target)
    return target


def build_release(out, *, skip_check=False, skip_desktop=False, runtime=None, desktop_exe=None):
    out = Path(out).resolve()
    version = update_release.sync_versions(ROOT)
    if not skip_check:
        run([sys.executable, "-B", "check.py"])
    if not skip_desktop:
        desktop_exe = build_desktop()
    update_release.build_package(ROOT, out, LIB_VERSION, refresh=True)
    full_package, full_metadata = update_release.build_full_package(
        ROOT, out, LIB_VERSION, runtime_source=runtime, desktop_exe=desktop_exe)
    verify_assets(out, version)
    print(f"更新包：{out / update_release.PACKAGE}")
    print(f"更新清单：{out / update_release.METADATA}")
    print(f"完整包：{full_package}")
    print(f"完整包清单：{full_metadata}")
    print("本地构建完成。确认后再执行打 tag 和 GitHub Release 发布。")
    return out


def verify_assets(out, version):
    full = f"{update_release.FULL_PACKAGE_PREFIX}-{version}"
    assets = []
    notes = update_release.release_notes(ROOT, version)
    files = update_release.program_files(ROOT)
    for kind, name in (("update", Path(update_release.PACKAGE).stem), ("full", full)):
        package = out / f"{name}.zip"
        metadata = out / f"{name}.json"
        manifest = update_release.read_json(metadata)
        if (not isinstance(manifest, dict) or manifest.get("format") != update_release.FORMAT or
                manifest.get("packageType") != kind or manifest.get("version") != version or
                manifest.get("archiveSchema") != LIB_VERSION or manifest.get("notes") != notes or
                manifest.get("bytes") != package.stat().st_size or
                manifest.get("sha256") != update_release.digest_file(package)):
            raise RuntimeError(f"{metadata.name} 与版本、发布说明或附件不一致，请重新构建")
        if kind == "update":
            update_release.validate_release(manifest)
            if not update_release.download_urls(version).keys() <= manifest.keys():
                raise RuntimeError("更新清单缺少官方下载地址")
        elif manifest.get("package") != package.name:
            raise RuntimeError("完整包清单中的文件名不一致")
        # 同一版本的构建也可能过期，逐一核对两个包中的程序文件。
        with zipfile.ZipFile(package) as archive:
            names = set(archive.namelist())
            if kind == "update":
                if names != set(files) | {update_release.METADATA}:
                    raise RuntimeError("更新包文件与程序清单不一致")
            else:
                required = {update_release.FULL_MARKER, update_release.DESKTOP_ICON,
                            update_release.DESKTOP_BINARY, "runtime/python/python.exe"}
                if not required <= names:
                    raise RuntimeError("完整包缺少首装文件")
            for entry, path in files.items():
                if entry not in names or archive.read(entry) != path.read_bytes():
                    raise RuntimeError(f"{package.name} 中的 {entry} 已过期，请重新构建")
        assets.extend([package, metadata])
    return assets, notes


def publish_release(out, confirm):
    version = update_release.check_versions(ROOT, out)
    tag = f"v{version}"
    if confirm != tag:
        raise RuntimeError(f"确认的标签必须与 VERSION 一致（{tag}）")
    assets, notes = verify_assets(out.resolve(), version)
    if not notes:
        raise RuntimeError(f"请在 CHANGELOG.md 中补充 {tag} 的发布说明")
    if run(["git", "status", "--porcelain"], stdout=subprocess.PIPE):
        raise RuntimeError("发布前请提交本次改动并确认工作区干净")
    if not shutil.which("gh"):
        raise RuntimeError("发布需要 GitHub CLI（gh）")
    # 只推送确认版本的标签。重试时已有同名标签必须指向同一提交。
    run(["git", "push", update_release.GITHUB + ".git", f"HEAD:refs/tags/{tag}"])
    repo = update_release.GITHUB.removeprefix("https://github.com/")
    run(["gh", "release", "create", tag, "--repo", repo, "--verify-tag",
         "--title", tag, "--notes-file", "-", *assets], input=notes.encode("utf-8"))


def main():
    if sys.platform == "win32":
        for stream in (sys.stdout, sys.stderr):
            if stream is not None and not stream.isatty() and hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    publish = commands.add_parser("publish", help="确认后推送版本标签并创建 GitHub Release")
    publish.add_argument("--out", type=Path, default=ROOT / "dist")
    publish.add_argument("--confirm", required=True, metavar="vX.Y.Z")
    build = commands.add_parser("build", help="只在本地构建")
    build.add_argument("--out", type=Path, default=ROOT / "dist")
    build.add_argument("--skip-check", action="store_true")
    build.add_argument("--skip-desktop", action="store_true")
    build.add_argument("--runtime", type=Path)
    build.add_argument("--desktop-exe", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "publish":
            publish_release(args.out, args.confirm)
        else:
            build_release(args.out, skip_check=args.skip_check, skip_desktop=args.skip_desktop,
                          runtime=args.runtime, desktop_exe=args.desktop_exe)
    except (OSError, RuntimeError, update_release.UpdateError, ValueError, zipfile.BadZipFile) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
