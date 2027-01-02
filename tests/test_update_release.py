import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

import release as publisher
import update_release as updater


class TestUpdateRelease(unittest.TestCase):
    def test_health_checks_version_and_instance_with_optional_capabilities(self):
        health = {"version": "1.10.0", "instance": "job", "upscale": True}
        for reply, expected in ((health, True), ({**health, "archiveReady": False}, False),
                                ({**health, "instance": "other"}, False),
                                ({**health, "version": "1.9.0"}, False), ({}, False), ([], False)):
            with self.subTest(reply=reply), patch.object(updater, "build_opener") as opener, \
                    patch.object(updater.time, "sleep"):
                opener.return_value.open.return_value = io.BytesIO(json.dumps(reply).encode())
                child = Mock()
                child.poll.side_effect = [None, 1]
                self.assertEqual(updater.wait_for_server(child, 1234, "1.10.0", "job"), expected)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        (self.base / "web").mkdir()
        (self.base / "web/index.html").write_text('<script src="/static/app.js?v=1.9.0"></script>', encoding="ascii")
        for name in ("server.py", "update_release.py", *updater.DOCS):
            (self.base / name).write_text("# old", encoding="ascii")
        (self.base / "VERSION").write_text("1.9.0\n", encoding="ascii")
        for name in ("data", "backups", "runtime"):
            (self.base / name).mkdir()
            (self.base / name / "keep").write_bytes(name.encode())

    def add_desktop(self):
        desktop = self.base / 'desktop'
        desktop.mkdir()
        (desktop / 'Cargo.toml').write_bytes(
            b'[package]\r\nname = "pea-desktop"\r\nversion = "1.9.0"\r\n[dependencies]\r\nlib = { version = "1.9.0" }\r\n')
        (desktop / 'Cargo.lock').write_bytes(
            b'version = 4\n[[package]]\nname = "lib"\nversion = "1.9.0"\n'
            b'[[package]]\nname = "pea-desktop"\nversion = "1.9.0"\n')
        (desktop / 'tauri.conf.json').write_bytes(b'{"version": "1.9.0", "app": {}}\n')
        return desktop

    def test_strict_root_version_rejected_before_build_or_sync(self):
        desktop = self.add_desktop()
        for invalid in ('1.9', 'v1.9.0', '1.09.0', '1.9.0-beta', '1.9.0+build', '1.9.0 ', '1.9.0\n2.0.0'):
            with self.subTest(invalid=invalid):
                (self.base / 'VERSION').write_text(invalid, encoding='utf-8')
                with self.assertRaisesRegex(updater.UpdateError, 'VERSION.*三段'):
                    updater.build_package(self.base, self.base / 'dist', 2)
                with self.assertRaisesRegex(updater.UpdateError, 'VERSION.*三段'):
                    updater.sync_versions(self.base)
        self.assertFalse((self.base / 'dist').exists())
        self.assertEqual(updater.read_json(desktop / 'tauri.conf.json')['version'], '1.9.0')

    def test_desktop_mismatch_blocks_packaging_and_names_the_field(self):
        desktop = self.add_desktop()
        (desktop / 'tauri.conf.json').write_bytes(b'{"version":"1.8.7"}')
        with self.assertRaisesRegex(updater.UpdateError, r'desktop/tauri.conf.json.*1.8.7.*1.9.0'):
            updater.build_package(self.base, self.base / 'dist', 2)
        self.assertFalse((self.base / 'dist').exists())

    def test_all_static_versions_checked_and_repaired_without_changing_other_parameters(self):
        self.add_desktop()
        index = self.base / 'web/index.html'
        original = (b'<script src="/static/app.js?v=1.9.0"></script>\r\n'
                    b'<link href="/static/style.css?a=b&amp;v=invalid#x">\r\n'
                    b'<script src="/static/new.js"></script>\r\n')
        index.write_bytes(original)
        with self.assertRaises(updater.UpdateError) as error:
            updater.check_versions(self.base)
        self.assertIn('web/index.html:2 /static/style.css', str(error.exception))
        self.assertIn('web/index.html:3 /static/new.js', str(error.exception))
        updater.sync_versions(self.base)
        self.assertEqual(index.read_bytes(), original.replace(b'invalid', b'1.9.0').replace(b'new.js', b'new.js?v=1.9.0'))
        index.write_bytes(b'<script src="/static/app.js?v=1.9.0&v=1.9.0"></script>')
        with self.assertRaisesRegex(updater.UpdateError, '重复'):
            updater.check_versions(self.base)

    def test_sync_preserves_dependency_versions_and_refreshes_both_manifests(self):
        desktop = self.add_desktop()
        out = updater.build_package(self.base, self.base / 'dist', 2)
        (self.base / 'VERSION').write_bytes(b'1.10.0\n')
        with self.assertRaises(updater.UpdateError) as error:
            updater.check_versions(self.base, out)
        for name in ('desktop/Cargo.toml', 'desktop/Cargo.lock', 'desktop/tauri.conf.json', 'web/index.html',
                     'pea-update.json', 'pea-update.zip!pea-update.json', 'pea-update.zip!VERSION'):
            self.assertIn(name, str(error.exception))
        self.assertEqual(updater.sync_versions(self.base), '1.10.0')
        self.assertIn(b'version = "1.10.0"\r\n[dependencies]\r\nlib = { version = "1.9.0" }',
                      (desktop / 'Cargo.toml').read_bytes())
        self.assertIn(b'name = "lib"\nversion = "1.9.0"', (desktop / 'Cargo.lock').read_bytes())
        release = updater.validate_release(updater.read_json(out / updater.METADATA))
        self.assertEqual(release['version'], '1.10.0')
        self.assertTrue(updater.read_json(out / updater.METADATA)['downloadUrl'].endswith('/v1.10.0/pea-update.zip'))
        updater.unpack_package(out / updater.PACKAGE, self.base / 'verified', release)
        updater.write_json(out / updater.METADATA, dict(release, version='1.10.0-dev'))
        with self.assertRaisesRegex(updater.UpdateError, r'pea-update.json.*1.10.0-dev'):
            updater.build_package(self.base, out, 2)

    def test_sync_rolls_back_files_if_packaging_fails(self):
        desktop = self.add_desktop()
        out = updater.build_package(self.base, self.base / 'dist', 2)
        files = [*desktop.iterdir(), self.base / 'web/index.html', out / updater.METADATA, out / updater.PACKAGE]
        before = {path: path.read_bytes() for path in files}
        (self.base / 'VERSION').write_bytes(b'2.0.0')
        replace = updater.os.replace

        def fail_manifest(source, target):
            if target == out / updater.METADATA:
                raise PermissionError('busy')
            return replace(source, target)

        with patch.object(updater.os, 'replace', side_effect=fail_manifest):
            with self.assertRaises(PermissionError):
                updater.sync_versions(self.base)
        self.assertEqual([p.name for p in files if p.read_bytes() != before[p]], [])
        self.assertEqual(updater.sync_versions(self.base), '2.0.0')

    def test_build_rejects_static_resource_version_mismatch(self):
        (self.base / "web/index.html").write_text('<script src="/static/app.js?v=1.8.9"></script>', encoding="ascii")
        with self.assertRaisesRegex(updater.UpdateError, "静态资源版本参数不一致"):
            updater.build_package(self.base, self.base / "dist", 2)

    def test_T14_preflight_actual_muse_program_and_preserve_data(self):
        # 仅生成临时验证包，在一次性假安装目录演练替换，不启动程序。
        root = Path(updater.__file__).resolve().parent
        out = updater.build_package(root, self.base / 'dist', 2)
        release = updater.validate_release(updater.read_json(out / updater.METADATA))
        self.assertEqual(release['archiveSchema'], 2)
        with zipfile.ZipFile(out / updater.PACKAGE) as archive:
            names = archive.namelist()
            self.assertIn('archive_core/assistant_exchange.py', names)
            self.assertTrue(all(n == updater.METADATA or updater.allowed_file(n) for n in names))
            self.assertFalse(any(n.startswith(('data/', 'logs/', 'backups/', 'tests/', '.muse-test/')) or
                                 n.endswith(('.pyc', '.tmp', '.zip', '.json')) and n != updater.METADATA for n in names))
        self.assertNotIn('data', updater.MANAGED)
        sentinel = self.base / 'data/library.json'
        sentinel.write_bytes(b'unchanged')
        work = updater.state_dir(self.base) / ('b' * 32)
        work.mkdir(parents=True)
        updater.unpack_package(out / updater.PACKAGE, work / 'new', release)
        updater.write_json(work / 'job.json', dict(old='1.9.0', new=release['version'], port=0))
        (work / 'stopped').touch()
        with patch.object(updater, 'start_program') as start:
            updater.apply_update(work)
            start.assert_called_once()
        self.assertTrue((self.base / 'archive_core/assistant_exchange.py').is_file())
        self.assertEqual(sentinel.read_bytes(), b'unchanged')

    def test_release_package_contains_only_program_files(self):
        probe = self.base / "web" / (".pea-check-" + "a" * 32 + ".tmp")
        probe.write_text('{"proof":"test"}', encoding="ascii")
        output = updater.build_package(self.base, self.base / "dist", 2)
        release = updater.validate_release(updater.read_json(output / updater.METADATA))
        with zipfile.ZipFile(output / updater.PACKAGE) as package:
            self.assertNotIn("web/" + probe.name, package.namelist())
            self.assertTrue(all(updater.allowed_file(name) or name == updater.METADATA for name in package.namelist()))
        self.assertEqual(updater.eligibility(release, "1.8.0", 2), "available")
        self.assertEqual(updater.eligibility(release, "1.9.0", 2), "current")
        self.assertEqual(updater.eligibility(release, "1.10.0", 2), "current")
        self.assertEqual(updater.eligibility(release, "1.8.0", 3), "incompatible")
        self.assertEqual(updater.eligibility(release, "0.8.0", 2), "incompatible")

    def test_optional_backend_package_compiles_all_modules_and_excludes_cache(self):
        modules = self.base / "archive_core"
        modules.mkdir()
        (modules / "schema.py").write_text("LIB_VERSION = 2", encoding="ascii")
        output = self.base / "dist"
        with self.assertRaisesRegex(updater.UpdateError, "模块入口"):
            updater.build_package(self.base, output, 2)
        (modules / "__init__.py").touch()
        (modules / "__pycache__").mkdir()
        (modules / "__pycache__/schema.pyc").write_bytes(b"cache")
        updater.build_package(self.base, output, 2)
        release = updater.read_json(output / updater.METADATA)
        target = self.base / "unpacked"
        updater.unpack_package(output / updater.PACKAGE, target, release)
        self.assertEqual(sorted(p.name for p in (target / "archive_core").iterdir()), ["__init__.py", "schema.py"])
        self.assertEqual((target / "archive_core/schema.py").read_bytes(), (modules / "schema.py").read_bytes())
        for name in ("schema.py", "web/schema.py", "archive_core/sub/schema.py", "archive_core/notes.json"):
            self.assertFalse(updater.allowed_file(name), name)
        (modules / "schema.py").write_text("def broken(", encoding="ascii")
        with self.assertRaises(SyntaxError):
            updater.build_package(self.base, output, 2)
        self.assertEqual(updater.digest_file(output / updater.PACKAGE), release["sha256"])
        self.assertEqual(updater.read_json(output / updater.METADATA), release)

    def test_manifest_addresses_and_legacy_format_one_installer(self):
        (self.base / "CHANGELOG.md").write_text("## [1.9.0] current\nnew\n## [1.8.0]\nold", encoding="utf-8")
        output = updater.build_package(self.base, self.base / "dist", 2)
        release = updater.read_json(output / updater.METADATA)
        self.assertEqual(release["packageType"], "update")
        self.assertEqual(release["notes"], "new")
        self.assertEqual(release["downloadUrl"], f"{updater.GITHUB}/releases/download/v1.9.0/pea-update.zip")
        self.assertEqual(release["mirrorDownloadUrl"], f"{updater.CNB}/-/releases/download/v1.9.0/pea-update.zip")
        self.assertEqual(updater.validate_release(release), release)
        with zipfile.ZipFile(output / updater.PACKAGE) as archive:
            self.assertEqual(json.loads(archive.read(updater.METADATA)),
                             {"format": 1, "version": "1.9.0", "archiveSchema": 2})
        for url in (release["mirrorDownloadUrl"], release["downloadUrl"].replace("1.9.0", "1.8.0"),
                    "https://github.com/other/repo/releases/download/v1.9.0/pea-update.zip"):
            with self.subTest(url=url), self.assertRaises(updater.UpdateError):
                updater.validate_release(dict(release, downloadUrl=url))

    def add_full_package_files(self):
        runtime = self.base / "runtime" / "python"
        runtime.mkdir()
        (runtime / "python.exe").write_bytes(b"runtime fixture")
        (self.base / updater.DESKTOP_BINARY).write_bytes(b"desktop fixture")
        (self.base / updater.DESKTOP_ICON).write_bytes(b"icon fixture")

    def test_full_package_contains_runtime_and_desktop_but_no_user_data(self):
        self.add_full_package_files()
        package, metadata = updater.build_full_package(self.base, self.base / "dist", 2)
        release = updater.read_json(metadata)
        self.assertEqual(release["packageType"], "full")
        self.assertEqual(release["sha256"], updater.digest_file(package))
        with self.assertRaises(updater.UpdateError):
            updater.validate_release(release)
        with zipfile.ZipFile(package) as archive:
            names = archive.namelist()
        self.assertIn(updater.FULL_MARKER, names)
        self.assertIn("runtime/python/python.exe", names)
        self.assertNotIn("runtime/keep", names)
        self.assertIn(updater.DESKTOP_BINARY, names)
        self.assertTrue(all(not name.startswith(("data/", "backups/", "config/")) for name in names))
        self.assertNotIn(updater.METADATA, names)

    def test_full_package_rejects_missing_python_or_invalid_runtime_zip(self):
        self.add_full_package_files()
        out = self.base / "dist"
        for name in ("runtime/python/Lib/only.py", "runtime/python/../private", "runtime/config.json"):
            with zipfile.ZipFile(self.base / "runtime.zip", "w") as archive:
                archive.writestr(name, b"fixture")
            with self.subTest(name=name), self.assertRaises(updater.UpdateError):
                updater.build_full_package(self.base, out, 2)
            self.assertFalse(list(out.glob("pea-full-*")))

    def test_publishing_checks_version_and_both_archives_before_running_commands(self):
        self.add_desktop()
        self.add_full_package_files()
        (self.base / "CHANGELOG.md").write_text("## [1.9.0]\nnew\n## [1.8.0]\nold", encoding="utf-8")
        out = updater.build_package(self.base, self.base / "dist", 2)
        package, metadata = updater.build_full_package(self.base, out, 2)
        with patch.object(publisher, "ROOT", self.base), patch.object(publisher, "run", return_value=b"") as run, \
                patch.object(publisher.shutil, "which", return_value="gh"):
            with self.assertRaises(RuntimeError):
                publisher.publish_release(out, "v1.8.0")
            run.assert_not_called()
            publisher.publish_release(out, "v1.9.0")
            push, create = run.call_args_list[-2:]
            self.assertEqual(push.args[0][-1], "HEAD:refs/tags/v1.9.0")
            self.assertEqual(create.args[0][:4], ["gh", "release", "create", "v1.9.0"])
            self.assertEqual(create.kwargs["input"], b"new")
            self.assertEqual(create.args[0][-4:], [out / updater.PACKAGE, out / updater.METADATA, package, metadata])
            run.reset_mock()
            package.write_bytes(b"modified")
            with self.assertRaises(RuntimeError):
                publisher.publish_release(out, "v1.9.0")
            run.assert_not_called()

    def test_integrity_and_path_whitelist_checked_before_extraction(self):
        package = self.base / updater.PACKAGE
        with zipfile.ZipFile(package, "w") as archive:
            archive.writestr("data/library.json", "{}")
        release = dict(format=1, version="1.10.0", archiveSchema=2, bytes=package.stat().st_size, sha256="0" * 64)
        with self.assertRaisesRegex(updater.UpdateError, "SHA-256"):
            updater.unpack_package(package, self.base / "unpack", release)
        release["sha256"] = updater.digest_file(package)
        with self.assertRaises(updater.UpdateError):
            updater.unpack_package(package, self.base / "unpack", release)
        self.assertFalse((self.base / "unpack").exists())
        self.assertFalse(updater.is_safe_download("https://example.com/package"))

    def test_falls_back_to_cnb_mirror_when_github_unreachable(self):
        payload = json.dumps({"format": 1, "version": "1.10.1", "archiveSchema": 2,
                              "bytes": 10, "sha256": "a" * 64, "notes": "n"}).encode()
        opened = []

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *_exc):
                return False

            def read(self, _size):
                return payload

        def fake_open(url, hosts=updater.GITHUB_HOSTS):
            opened.append(url)
            if "github.com" in url:
                raise updater.URLError("blocked")
            return FakeResponse()

        with patch.object(updater, "open_release", side_effect=fake_open):
            release = updater.fetch_release()
        self.assertEqual(release["source"], "CNB")
        self.assertEqual(release["version"], "1.10.1")
        self.assertTrue(opened[0].startswith(updater.GITHUB))
        self.assertTrue(opened[1].startswith(updater.CNB))
        self.assertIn("/-/releases/latest/download/", opened[1])
        base, hosts = updater.release_source(release)
        self.assertTrue(base.startswith(updater.CNB))
        self.assertIn("/-/releases", base)
        self.assertEqual(hosts, updater.CNB_HOSTS)
        self.assertFalse(updater.is_safe_download("https://cnb.cool.example.com/package", updater.CNB_HOSTS))

        def not_found(url, hosts=updater.GITHUB_HOSTS):
            raise updater.HTTPError(url, 404, "Not Found", None, None)

        with patch.object(updater, "open_release", side_effect=not_found):
            self.assertIsNone(updater.fetch_release())

    def test_download_package_uses_manifest_address_for_selected_source(self):
        release = dict(version="1.10.1", bytes=7, **updater.download_urls("1.10.1"))
        for source, field, hosts in (("GitHub", "downloadUrl", updater.GITHUB_HOSTS),
                                     ("CNB", "mirrorDownloadUrl", updater.CNB_HOSTS)):
            target = self.base / (source + ".zip")
            with patch.object(updater, "open_release", return_value=io.BytesIO(b"package")) as opened:
                updater.download_package(dict(release, source=source), target)
            opened.assert_called_once_with(release[field], hosts)
            self.assertEqual(target.read_bytes(), b"package")

    def test_startup_check_runs_once_even_offline_and_manual_can_retry(self):
        coordinator = updater.Coordinator(Mock(), self.base, "1.9.0", 2)
        with patch.object(updater, "open_release", side_effect=TimeoutError) as offline:
            with self.assertRaises(updater.UpdateError):
                coordinator.check("1.9.0", startup=True)
            self.assertEqual(coordinator.check("1.9.0", startup=True)["status"], "skipped")
            self.assertEqual(offline.call_count, 2)
        for version, status in (("1.10.0", "available"), ("1.9.0", "current"), ("1.8.99", "current")):
            release = dict(version=version, archiveSchema=2)
            with patch.object(updater, "fetch_release", return_value=release) as fetch:
                self.assertEqual(coordinator.check("1.9.0")["status"], status)
                fetch.assert_called_once()

    def test_interrupted_download_restarts_from_mirror_with_original_hash(self):
        release = dict(version="1.10.0", bytes=7, source="GitHub", **updater.download_urls("1.10.0"))
        primary = io.BytesIO()
        primary.read = Mock(side_effect=[b"partial", TimeoutError()])
        target = self.base / "download.zip"
        with patch.object(updater, "open_release", side_effect=[primary, io.BytesIO(b"package")]) as opened:
            updater.download_package(release, target)
        self.assertEqual([call.args[0] for call in opened.call_args_list],
                         [release["downloadUrl"], release["mirrorDownloadUrl"]])
        self.assertEqual(target.read_bytes(), b"package")

    def test_confirmed_download_keeps_only_verified_pair_and_does_not_stop_server(self):
        server = Mock()
        coordinator = updater.Coordinator(server, self.base, "1.8.0", 2)
        out = updater.build_package(self.base, self.base / "dist", 2)
        metadata = (out / updater.METADATA).read_bytes()
        package = (out / updater.PACKAGE).read_bytes()
        root = updater.state_dir(self.base)
        with patch.object(updater, "open_release", side_effect=[io.BytesIO(metadata), io.BytesIO(metadata),
                                                                io.BytesIO(package)]) as opened, \
                patch.object(updater.subprocess, "Popen") as launch:
            checked = coordinator.check("1.8.0", startup=True)
            self.assertEqual(checked["status"], "available")
            self.assertEqual(opened.call_count, 1)
            self.assertFalse(root.exists())
            job = coordinator.start(checked["release"], "1.8.0")
            coordinator.worker.join(timeout=5)
            state = coordinator.status()
            self.assertEqual(state["phase"], "ready", state)
            self.assertEqual(state["message"], "已就绪，重启后更新")
            self.assertEqual({item.name for item in (root / job).iterdir()}, {updater.PACKAGE, updater.METADATA})
            self.assertEqual((root / job / updater.PACKAGE).read_bytes(), package)
            self.assertEqual(updater.read_json(root / job / updater.METADATA)["sha256"], state["sha256"])
            self.assertIsNone(coordinator.ready)
            server.shutdown.assert_not_called()
            launch.assert_not_called()
            other = updater.Coordinator(Mock(), self.base, "1.8.0", 2)
            self.assertEqual(other.check("1.8.0", startup=True)["status"], "ready")
            with self.assertRaises(updater.UpdateError):
                other.start(checked["release"], "1.8.0")
            self.assertEqual(opened.call_count, 3)
            (root / job / updater.PACKAGE).write_bytes(b"changed after download")
            failed = other.status()
            self.assertEqual(failed["phase"], "failed")
            self.assertEqual(failed["report"]["operation"], "复核更新包")
            self.assertFalse((root / job).exists())
            with patch.object(updater, "fetch_release", return_value=checked["release"]):
                self.assertEqual(other.check("1.8.0")["status"], "available")

    def test_changed_manifest_or_damaged_mirror_never_leaves_a_download(self):
        coordinator = updater.Coordinator(Mock(), self.base, "1.8.0", 2)
        out = updater.build_package(self.base, self.base / "dist", 2)
        expected = updater.read_json(out / updater.METADATA)
        root = updater.state_dir(self.base)
        damaged = b"!" * expected["bytes"]
        for release, count in ((dict(expected, sha256="0" * 64), 1),
                               (dict(expected, downloadUrl="https://example.org/changed.zip"), 1),
                               (dict(expected, notes="changed after confirmation"), 1),
                               (dict(expected, bytes=expected["bytes"] + 1), 1),
                               (expected, 3)):
            responses = [io.BytesIO(json.dumps(release).encode()), TimeoutError(), io.BytesIO(damaged)]
            with patch.object(updater, "open_release", side_effect=responses) as opened:
                job = coordinator.start(expected, "1.8.0")
                coordinator.worker.join(timeout=5)
                state = coordinator.status()
                self.assertEqual(opened.call_count, count)
                self.assertEqual(state["phase"], "failed")
                self.assertEqual(state["report"]["batch"], job)
                self.assertNotIn("example.org", str(state))
                self.assertEqual([p.name for p in root.iterdir()], ["state.json"])

    def test_state_replace_retries_transient_reader_conflict(self):
        root = updater.state_dir(self.base)
        root.mkdir()
        updater.set_state(root, "job", "downloading", "校验中")
        target = root / "state.json"
        original = target.read_bytes()
        replace = updater.os.replace
        attempts = []

        def busy_once(source, dest):
            if dest == target:
                self.assertEqual(target.read_bytes(), original)
                attempts.append(updater.read_json(source))
                if len(attempts) == 1:
                    raise PermissionError(13, "正在读取")
            return replace(source, dest)

        with patch.object(updater.os, "replace", side_effect=busy_once), patch.object(updater.time, "sleep"):
            updater.set_state(root, "job", "failed", "校验失败")
        self.assertEqual(len(attempts), 2)
        self.assertEqual(updater.update_state(root), attempts[-1])
        self.assertEqual(attempts[-1]["phase"], "failed")
        self.assertEqual(list(root.iterdir()), [target])

    def test_failed_state_busy_keeps_checksum_error_and_allows_new_job(self):
        server = Mock()
        coordinator = updater.Coordinator(server, self.base, "1.9.0", 2)
        root = updater.state_dir(self.base)
        target = root / "state.json"
        release = dict(version="1.10.0", archiveSchema=2, bytes=3, sha256="0" * 64)
        replace = updater.os.replace
        failures = []

        def block_failed(source, dest):
            if dest == target and updater.read_json(source)["phase"] == "failed":
                failures.append(source)
                raise PermissionError(13, "状态文件持续占用")
            return replace(source, dest)

        def start_and_wait():
            job = coordinator.start(release, "1.9.0")
            coordinator.worker.join(timeout=5)
            self.assertFalse(coordinator.worker.is_alive())
            self.assertIsNone(coordinator.ready)
            return job

        # 下载替身只提供损坏内容，仍由真实校验流程验证 SHA-256。
        with patch.object(updater, "fetch_release", return_value=release), \
                patch.object(updater, "download_package", side_effect=lambda _, path: path.write_bytes(b"bad")), \
                patch.object(updater.subprocess, "Popen") as launch, patch.object(updater.time, "sleep"), \
                patch.object(updater.threading, "excepthook") as uncaught:
            with patch.object(updater.os, "replace", side_effect=block_failed):
                first = start_and_wait()
            uncaught.assert_not_called()
            self.assertGreater(len(failures), 1)
            self.assertTrue(all(not path.exists() for path in failures))
            self.assertEqual(updater.update_state(root)["phase"], "downloading")
            failed = coordinator.status()
            self.assertEqual((failed["job"], failed["phase"]), (first, "failed"))
            self.assertIn("SHA-256", failed["message"])
            second = start_and_wait()
            self.assertNotEqual(second, first)
            current = coordinator.status()
            self.assertEqual((current["job"], current["phase"]), (second, "failed"))
            self.assertEqual(current, updater.update_state(root))
            self.assertIn("SHA-256", current["message"])
            uncaught.assert_not_called()
            launch.assert_not_called()
            server.shutdown.assert_not_called()

    def test_initial_state_busy_rejects_install_before_worker(self):
        coordinator = updater.Coordinator(Mock(), self.base, "1.9.0", 2)
        release = dict(version="1.10.0", sha256="0" * 64)
        with patch.object(updater.os, "replace", side_effect=PermissionError(13, "占用")), \
                patch.object(updater.time, "sleep"), patch.object(updater.threading, "Thread") as worker:
            with self.assertRaises(updater.UpdateError) as error:
                coordinator.start(release, "1.9.0")
            self.assertTrue(str(error.exception).strip())
            worker.assert_not_called()
        self.assertEqual(list(updater.state_dir(self.base).iterdir()), [])

    def test_inactive_download_is_stale_but_installer_handoff_is_current(self):
        root = updater.state_dir(self.base)
        root.mkdir()
        updater.set_state(root, "previous", "downloading", "旧下载")
        coordinator = updater.Coordinator(Mock(), self.base, "1.9.0", 2)
        stale = coordinator.status()
        self.assertEqual((stale["job"], stale["phase"]), ("previous", "failed"))
        self.assertEqual(updater.update_state(root)["phase"], "downloading")
        for phase in ("restarting", "installed", "rolled-back"):
            with self.subTest(phase=phase):
                updater.set_state(root, "runner", phase, "安装器交接")
                self.assertEqual(coordinator.status(), updater.update_state(root))

    def test_interrupted_module_install_restores_every_moved_file(self):
        work = self.base / ".pea-updates/fixture"
        new = work / "new"
        (new / "archive_core").mkdir(parents=True)
        (new / "archive_core/__init__.py").touch()
        (new / "VERSION").write_bytes(b"1.10.0")
        (new / "server.py").write_bytes(b"# new")
        (self.base / "archive_core").mkdir()
        (self.base / "archive_core/__init__.py").write_bytes(b"# old")
        (work / "stopped").touch()
        updater.write_json(work / "job.json", {"old": "1.9.0", "new": "1.10.0", "port": 12345})
        replace = updater.os.replace

        def fail_move(source, target):
            if source == new / "archive_core":
                raise PermissionError("busy")
            return replace(source, target)

        with patch.object(updater.os, "replace", side_effect=fail_move), patch.object(updater, "start_program") as start:
            updater.apply_update(work)
        start.assert_called_once_with(self.base, work, "1.9.0", 12345, "fixture")
        self.assertEqual(updater.update_state(work.parent)["phase"], "rolled-back")
        self.assertEqual((self.base / "archive_core/__init__.py").read_bytes(), b"# old")
        self.assertEqual((self.base / "server.py").read_bytes(), b"# old")
        self.assertEqual((self.base / "VERSION").read_text().strip(), "1.9.0")
        self.assertEqual((new / "server.py").read_bytes(), b"# new")

    def test_failed_start_restores_program_and_preserves_data(self):
        work = self.base / ".pea-updates/fixture"
        new = work / "new"
        (new / "web").mkdir(parents=True)
        (new / "web/index.html").write_text("new", encoding="ascii")
        (new / "VERSION").write_text("1.10.0\n", encoding="ascii")
        modules = self.base / "archive_core"
        modules.mkdir()
        (modules / "old.py").write_bytes(b"# old")
        (new / "archive_core").mkdir()
        (new / "archive_core/schema.py").write_bytes(b"# new")
        (work / "stopped").touch()
        updater.write_json(work / "job.json", {"old": "1.9.0", "new": "1.10.0", "port": 12345})
        versions = []

        def start(base, _work, version, port, _job):
            self.assertEqual(port, 12345)
            self.assertEqual((base / "VERSION").read_text().strip(), version)
            versions.append((version, [p.name for p in modules.iterdir()]))
            if version == "1.10.0":
                raise updater.UpdateError("test startup failure")

        with patch.object(updater, "start_program", side_effect=start):
            updater.apply_update(work)
        self.assertEqual(versions, [("1.10.0", ["schema.py"]), ("1.9.0", ["old.py"])])
        self.assertEqual(updater.update_state(work.parent)["phase"], "rolled-back")
        self.assertEqual((self.base / "web/index.html").read_text(), '<script src="/static/app.js?v=1.9.0"></script>')
        self.assertEqual((modules / "old.py").read_bytes(), b"# old")
        self.assertEqual((new / "archive_core/schema.py").read_bytes(), b"# new")
        for name in ("data", "backups", "runtime"):
            self.assertEqual((self.base / name / "keep").read_bytes(), name.encode())
