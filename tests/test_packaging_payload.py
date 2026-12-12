"""当前发行候选包静态合同；只用临时文件和模拟PE清单，不启动任何EXE。"""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from skibo.runtime_identity import BUILD_INFO_NAME, make_build_info
from tools import build_desktop as builder
from tools import check_desktop_artifact as artifact


BASELINE = 'special_kibo_outputs/patrol_routes_baseline.json'


def write_file(root, relative, content):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def file_entries(root):
    return [{'path': path.relative_to(root).as_posix(), 'size': path.stat().st_size,
             'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
            for path in sorted(root.rglob('*')) if path.is_file()]


class PackagingFixture(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.bundle = self.root / 'dist' / builder.PRODUCT_NAME
        self.embedded = self.bundle / '_internal'
        self.manifest = self.root / 'artifact-manifest.json'
        self.payload = {'schema': 1, 'commercial_status': 'unapproved', 'files': [], 'external_inputs': []}
        for relative in ('APAP-实机.exe', '_internal/frontend/dist/index.html',
                         *('_internal/' + value for value in builder.NATIVE_HOSTS)):
            write_file(self.bundle, relative, ('fixture:' + relative).encode('utf-8'))
        write_file(self.embedded, 'release-policy.json', b'{"files": []}')
        self.save_manifest()
        self.levels = self.enterContext(patch.object(artifact, 'manifest_level', return_value='requireAdministrator'))
        self.enterContext(patch.object(artifact.subprocess, 'Popen', side_effect=AssertionError('禁止启动进程')))
        self.enterContext(patch.object(artifact.subprocess, 'run', side_effect=AssertionError('禁止执行命令')))

    def save_manifest(self, *, refresh_files=True):
        if refresh_files:
            self.payload['files'] = file_entries(self.bundle)
        self.manifest.write_text(json.dumps(self.payload, ensure_ascii=False), encoding='utf-8')

    def inspect(self):
        return artifact.inspect_bundle(self.bundle, self.manifest)

    def assert_failure(self, report, message):
        self.assertFalse(report['ok'], report)
        self.assertTrue(any(message in failure for failure in report['failures']), report)

    def add_ocr(self):
        for relative in builder.OCR_MODEL_FILES:
            write_file(self.bundle, relative, ('ocr:' + relative).encode('utf-8'))
        self.save_manifest()


class BundlePayloadContracts(PackagingFixture):
    def test_current_single_admin_entry_passes(self):
        report = self.inspect()
        self.assertTrue(report['ok'], report)
        self.assertEqual(report['levels'], {'APAP-实机.exe': 'requireAdministrator'})
        self.assertEqual(report['commercial_status'], 'unapproved')
        self.assertTrue(report['current_product'])
        self.levels.assert_called_once_with(self.bundle / 'APAP-实机.exe')

    def test_current_entry_is_required_and_must_request_administrator(self):
        self.levels.return_value = 'asInvoker'
        self.assert_failure(self.inspect(), '实机入口必须声明管理员权限')
        (self.bundle / 'APAP-实机.exe').unlink()
        self.save_manifest()
        self.assert_failure(self.inspect(), '入口缺失或未列入清单')

    def test_every_native_host_must_exist_and_be_listed(self):
        self.assertIn('native/apap_input_host.exe', builder.NATIVE_HOSTS)
        for relative in builder.NATIVE_HOSTS:
            name = '_internal/' + relative
            path = self.bundle / name
            original = path.read_bytes()
            with self.subTest(relative=relative, case='missing'):
                path.unlink()
                self.save_manifest()
                self.assert_failure(self.inspect(), '原生宿主缺失或未列入清单：' + name)
            path.write_bytes(original)
            self.save_manifest()
            with self.subTest(relative=relative, case='unlisted'):
                self.payload['files'] = [item for item in self.payload['files'] if item['path'] != name]
                self.save_manifest(refresh_files=False)
                self.assert_failure(self.inspect(), '原生宿主缺失或未列入清单：' + name)
            self.save_manifest()

    def test_optional_complete_ocr_at_bundle_root_passes(self):
        self.add_ocr()
        report = self.inspect()
        self.assertTrue(report['ok'], report)

    def test_partial_ocr_fails_even_with_matching_manifest(self):
        self.add_ocr()
        for relative in builder.OCR_MODEL_FILES:
            path = self.bundle / relative
            original = path.read_bytes()
            with self.subTest(relative=relative):
                path.unlink()
                self.save_manifest()
                self.assert_failure(self.inspect(), 'OCR文件缺失或为空：' + relative)
            path.write_bytes(original)
            self.save_manifest()

    def test_ocr_hash_corruption_and_manifested_empty_files_fail(self):
        self.add_ocr()
        for relative in builder.OCR_MODEL_FILES:
            path = self.bundle / relative
            original = path.read_bytes()
            with self.subTest(relative=relative, case='hash'):
                path.write_bytes(b'x' * len(original))
                self.assert_failure(self.inspect(), '文件缺失或大小/哈希不符：' + relative)
            with self.subTest(relative=relative, case='empty'):
                path.write_bytes(b'')
                self.save_manifest()
                self.assert_failure(self.inspect(), 'OCR文件缺失或为空：' + relative)
            path.write_bytes(original)
            self.save_manifest()

    def test_ocr_does_not_allow_extra_files_or_internal_placement(self):
        self.add_ocr()
        extra = write_file(self.bundle, 'local-ocr/extra.json', b'{}')
        self.save_manifest()
        self.assert_failure(self.inspect(), 'OCR包含非合同文件')
        extra.unlink()
        for relative in builder.OCR_MODEL_FILES:
            path = self.bundle / relative
            write_file(self.embedded, relative, path.read_bytes())
            path.unlink()
        self.save_manifest()
        self.assert_failure(self.inspect(), 'OCR必须位于包根local-ocr')

    def test_maps_and_user_data_are_banned_even_when_manifested(self):
        for relative in ('assets/map/private_basemap.png', '_internal/assets/map/private_basemap.png',
                         'assets/map/private.json', 'configs/SpecialKiboScanTask.json',
                         '_internal/configs/user.json', 'checkpoints/run.json',
                         'special_kibo_outputs/patrol_routes.json',
                         '_internal/special_kibo_outputs/patrol_routes.json'):
            with self.subTest(relative=relative):
                path = write_file(self.bundle, relative, b'private')
                self.save_manifest()
                self.assert_failure(self.inspect(), '目录包含禁止内容')
                path.unlink()
        self.save_manifest()

    def test_resource_rights_are_checked_in_both_resource_roots(self):
        for relative in ('_internal/frontend/dist/unlicensed.svg', 'assets/unlicensed.png'):
            with self.subTest(relative=relative):
                path = write_file(self.bundle, relative, b'unlicensed-fixture')
                self.save_manifest()
                self.assert_failure(self.inspect(), '素材不在精确许可/哈希白名单')
                path.unlink()
        self.save_manifest()

    def test_commercial_and_local_brand_approval_gates_remain(self):
        self.payload['commercial_status'] = 'approved'
        self.save_manifest()
        self.assert_failure(self.inspect(), '工程包商业状态必须保持unapproved')
        self.payload['commercial_status'] = 'unapproved'
        self.payload.update(local_brand=True, brand_redistribution='not_approved')
        self.save_manifest()
        self.assert_failure(self.inspect(), '本机品牌包须显式按local-brand核对')
        report = artifact.inspect_bundle(self.bundle, self.manifest, local_brand=True)
        self.assertTrue(report['ok'], report)
        self.payload['brand_redistribution'] = 'approved'
        self.save_manifest()
        self.assert_failure(artifact.inspect_bundle(self.bundle, self.manifest, local_brand=True),
                            '且保持not_approved')

    def test_legacy_retains_two_entry_permission_checks(self):
        self.bundle = self.root / 'dist' / builder.LEGACY_PRODUCT_NAME
        for suffix in ('.exe', '-Admin.exe'):
            write_file(self.bundle, builder.LEGACY_PRODUCT_NAME + suffix, b'legacy')
        self.save_manifest()
        self.levels.side_effect = lambda path: 'requireAdministrator' if path.name.endswith('-Admin.exe') else 'asInvoker'
        report = artifact.inspect_bundle(self.bundle, self.manifest, legacy=True)
        self.assertTrue(report['ok'], report)
        self.assertFalse(report['current_product'])
        self.assertEqual(len(report['levels']), 2)
        (self.bundle / (builder.LEGACY_PRODUCT_NAME + '-Admin.exe')).unlink()
        self.save_manifest()
        self.assert_failure(artifact.inspect_bundle(self.bundle, self.manifest, legacy=True), '普通/管理员分离约定')

    def test_current_window_options_are_rejected_before_inspection(self):
        missing_build = self.root / 'not-created'
        for options in (['--smoke'], ['--data-roots'], ['--smoke', '--data-roots']):
            with self.subTest(options=options), patch.object(sys, 'argv',
                    ['check_desktop_artifact', '--build', str(missing_build), *options]), \
                    patch.object(artifact, 'inspect_bundle') as inspect, redirect_stderr(io.StringIO()) as stderr:
                with self.assertRaises(SystemExit) as error:
                    artifact.main()
                self.assertEqual(error.exception.code, 2)
                self.assertIn('管理员入口', stderr.getvalue())
                self.assertIn('--legacy', stderr.getvalue())
                inspect.assert_not_called()
                self.assertFalse(missing_build.exists())


class SourcePayloadContracts(PackagingFixture):
    def setUp(self):
        super().setUp()
        self.stage = self.root / 'staging'
        self.project = self.root / 'project'
        relatives = (set(builder.REQUIRED_INPUTS) | set(builder.NATIVE_HOSTS)
                     | builder.PROGRAM_MAP_ASSETS | builder.BUILTIN_RESOURCE_FILES)
        contents = {relative: ('source:' + relative).encode('utf-8') for relative in relatives}
        contents['pyproject.toml'] = b'[project]\nversion = "0.3.0.post89"\n'
        policy = {'files': [{'path': relative, 'sha256': hashlib.sha256(content).hexdigest(),
                             'license': 'MIT', 'category': 'test-fixture'}
                            for relative, content in contents.items() if relative != 'release-policy.json']}
        contents['release-policy.json'] = json.dumps(policy).encode('utf-8')
        for relative, content in contents.items():
            write_file(self.stage, relative, content)
            write_file(self.project, relative, content)
            if (relative.startswith('frontend/dist/') or relative in builder.NATIVE_HOSTS
                    or relative in builder.PROGRAM_MAP_ASSETS or relative in (BASELINE, 'release-policy.json')):
                write_file(self.embedded, relative, content)
            if relative in builder.BUILTIN_RESOURCE_FILES:
                write_file(self.bundle, relative, content)
        self.payload['builtin_resource_files'] = sorted(builder.BUILTIN_RESOURCE_FILES)
        self.save_sources()

    def save_sources(self):
        self.payload['source_files'] = file_entries(self.stage)
        info = make_build_info('0.3.0.post89', self.payload['source_files'], '2026-12-08T00:00:00Z')
        content = (json.dumps(info, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
        self.payload.update(build_info=info, build_info_sha256=hashlib.sha256(content).hexdigest())
        write_file(self.root, BUILD_INFO_NAME, content)
        write_file(self.embedded, BUILD_INFO_NAME, content)
        self.save_manifest()

    def source_report(self):
        return artifact.inspect_sources(self.root, self.project)

    def add_ocr_sources(self, *, external=True):
        for relative in builder.OCR_MODEL_FILES:
            content = ('ocr:' + relative).encode('utf-8')
            write_file(self.stage, relative, content)
            write_file(self.bundle, relative, content)
            if not external:
                write_file(self.project, relative, content)
        self.payload['external_inputs'] = list(builder.OCR_MODEL_FILES) if external else []
        self.payload['builtin_resource_files'] += list(builder.OCR_MODEL_FILES)
        self.save_sources()

    def test_complete_current_sources_and_payload_pass(self):
        self.assertIsInstance(builder.BUILTIN_RESOURCE_FILES, frozenset)
        self.assertTrue(builder.BUILTIN_RESOURCE_FILES)
        self.assertTrue({'models/arrow_cnn.npz', 'assets/map/world_buoy_cnn.npz'} <= builder.PROGRAM_MAP_ASSETS)
        for report in (self.inspect(), self.source_report()):
            self.assertTrue(report['ok'], report)

    def test_embedded_frontend_native_program_assets_and_baseline_keep_source_hashes(self):
        for relative in ('frontend/dist/index.html', *builder.NATIVE_HOSTS,
                         *sorted(builder.PROGRAM_MAP_ASSETS), BASELINE):
            path = self.embedded / relative
            original = path.read_bytes()
            with self.subTest(relative=relative):
                path.write_bytes(b'x' * len(original))
                self.save_manifest()
                self.assert_failure(self.source_report(), '输入哈希不符：' + relative)
            path.write_bytes(original)
        self.save_manifest()

    def test_builtin_resources_are_checked_at_bundle_root(self):
        relative = sorted(builder.BUILTIN_RESOURCE_FILES)[0]
        path = self.bundle / relative
        original = path.read_bytes()
        write_file(self.embedded, relative, original)
        path.unlink()
        self.save_manifest()
        self.assert_failure(self.source_report(), '包根通用资源输入哈希不符：' + relative)
        path.write_bytes(b'x' * len(original))
        self.save_manifest()
        self.assert_failure(self.source_report(), '包根通用资源输入哈希不符：' + relative)

    def test_unbundled_builds_allow_missing_or_empty_builtin_list(self):
        for relative in builder.BUILTIN_RESOURCE_FILES:
            (self.bundle / relative).unlink()
            if relative not in builder.REQUIRED_INPUTS:
                (self.stage / relative).unlink()
                (self.project / relative).unlink()
        self.payload.pop('builtin_resource_files')
        self.save_sources()
        for declared in (False, True):
            with self.subTest(declared=declared):
                if declared:
                    self.payload['builtin_resource_files'] = []
                    self.save_manifest()
                for report in (self.inspect(), self.source_report()):
                    self.assertTrue(report['ok'], report)

    def test_only_declared_builtin_resources_require_root_hashes(self):
        relative, unlisted = sorted(builder.BUILTIN_RESOURCE_FILES)[:2]
        self.payload['builtin_resource_files'] = [relative]
        (self.bundle / unlisted).unlink()
        self.save_manifest()
        report = self.source_report()
        self.assertTrue(report['ok'], report)
        path = self.bundle / relative
        path.write_bytes(b'x' * path.stat().st_size)
        self.save_manifest()
        self.assert_failure(self.source_report(), '包根通用资源输入哈希不符：' + relative)

    def test_external_builtin_resource_skips_workspace_but_keeps_staging_and_root_hashes(self):
        relative = 'assets/images/interact_f_key.png'
        self.assertIn(relative, builder.BUILTIN_RESOURCE_FILES)
        (self.project / relative).unlink()
        self.payload['external_inputs'] = [relative]
        self.save_manifest()
        for report in (self.inspect(), self.source_report()):
            self.assertTrue(report['ok'], report)
        for root, label in ((self.stage, 'staging'), (self.bundle, '包根通用资源')):
            path = root / relative
            original = path.read_bytes()
            with self.subTest(root=label):
                path.write_bytes(b'x' * len(original))
                self.save_manifest()
                self.assert_failure(self.source_report(), label + '输入哈希不符：' + relative)
            path.write_bytes(original)
        self.save_manifest()

    def test_unknown_external_resource_does_not_exempt_workspace_hash(self):
        relative = 'assets/images/unlisted_fixture.png'
        write_file(self.stage, relative, b'external-fixture')
        write_file(self.bundle, relative, b'external-fixture')
        self.payload['external_inputs'] = [relative]
        self.save_sources()
        report = self.source_report()
        self.assert_failure(report, 'external_inputs包含非资源合同路径：' + relative)
        self.assert_failure(report, '工作区输入哈希不符：' + relative)

    def test_builtin_list_rejects_unknown_and_unrecorded_resources(self):
        relative = 'assets/images/unlisted_fixture.png'
        self.payload['builtin_resource_files'] = [relative]
        self.save_manifest()
        self.assert_failure(self.source_report(), 'builtin_resource_files包含非资源合同路径：' + relative)
        relative = 'assets/images/interact_f_key.png'
        self.payload['builtin_resource_files'] = [relative]
        (self.stage / relative).unlink()
        self.save_sources()
        self.assert_failure(self.source_report(), 'builtin_resource_files未列入source_files：' + relative)

    def test_external_ocr_skips_only_workspace_copy(self):
        self.add_ocr_sources()
        self.assertFalse((self.project / 'local-ocr').exists())
        for report in (self.inspect(), self.source_report()):
            self.assertTrue(report['ok'], report)
        for relative in builder.OCR_MODEL_FILES:
            write_file(self.project, relative, b'unrelated-local-copy')
        report = self.source_report()
        self.assertTrue(report['ok'], report)
        (self.project / 'app_desktop.py').write_bytes(b'stale')
        self.assert_failure(self.source_report(), '工作区输入哈希不符：app_desktop.py')

    def test_external_ocr_staging_and_bundle_hashes_remain_required(self):
        self.add_ocr_sources()
        for root, label in ((self.stage, 'staging'), (self.bundle, '包内OCR')):
            for relative in builder.OCR_MODEL_FILES:
                path = root / relative
                original = path.read_bytes()
                with self.subTest(root=label, relative=relative):
                    path.write_bytes(b'x' * len(original))
                    self.save_manifest()
                    self.assert_failure(self.source_report(), label + '输入哈希不符：' + relative)
                path.write_bytes(original)
        self.save_manifest()

    def test_external_exemption_is_per_file_and_local_ocr_is_checked(self):
        self.add_ocr_sources(external=False)
        report = self.source_report()
        self.assertTrue(report['ok'], report)
        relative = builder.OCR_MODEL_FILES[0]
        (self.project / relative).unlink()
        self.assert_failure(self.source_report(), '工作区输入哈希不符：' + relative)
        self.payload['external_inputs'] = [relative]
        self.save_manifest()
        report = self.source_report()
        self.assertTrue(report['ok'], report)
        other = builder.OCR_MODEL_FILES[1]
        (self.project / other).unlink()
        self.assert_failure(self.source_report(), '工作区输入哈希不符：' + other)

    def test_external_inputs_reject_unknown_paths_without_exempting_source(self):
        self.add_ocr_sources()
        (self.project / 'app_desktop.py').unlink()
        for relative in ('app_desktop.py', builder.NATIVE_HOSTS[0], 'local-ocr/extra.onnx',
                         'local-ocr/../app_desktop.py', 'local-ocr/rec/./rec.onnx',
                         builder.OCR_MODEL_FILES[0].upper(), builder.OCR_MODEL_FILES[0].replace('/', '\\')):
            with self.subTest(relative=relative):
                self.payload['external_inputs'] = [*builder.OCR_MODEL_FILES, relative]
                self.save_manifest()
                report = self.source_report()
                self.assert_failure(report, 'external_inputs包含非资源合同路径')
                self.assert_failure(report, '工作区输入哈希不符：app_desktop.py')

    def test_resource_lists_reject_duplicates_and_non_string_lists(self):
        self.add_ocr_sources()
        for field in ('external_inputs', 'builtin_resource_files'):
            original = self.payload[field]
            with self.subTest(field=field, case='duplicate'):
                self.payload[field] = [*builder.OCR_MODEL_FILES, builder.OCR_MODEL_FILES[0]]
                self.save_manifest()
                self.assert_failure(self.source_report(), field + '包含重复路径')
            for invalid in (None, builder.OCR_MODEL_FILES[0], {'path': builder.OCR_MODEL_FILES[0]}, [42], [[]]):
                with self.subTest(field=field, invalid=invalid):
                    self.payload[field] = invalid
                    self.save_manifest()
                    self.assert_failure(self.source_report(), field + '必须是路径字符串列表')
            self.payload[field] = original
        self.save_manifest()

    def test_external_inputs_must_be_recorded_in_source_files(self):
        self.add_ocr_sources()
        relative = builder.OCR_MODEL_FILES[0]
        (self.stage / relative).unlink()
        self.save_sources()
        self.assert_failure(self.source_report(), 'external_inputs未列入source_files：' + relative)

    def test_ocr_cannot_be_added_only_to_artifact_manifest(self):
        self.add_ocr()
        self.assert_failure(self.source_report(), '包内OCR缺少构建输入记录')

    def test_manifested_empty_ocr_source_and_payload_are_rejected(self):
        self.add_ocr_sources()
        relative = builder.OCR_MODEL_FILES[0]
        (self.stage / relative).write_bytes(b'')
        (self.bundle / relative).write_bytes(b'')
        self.save_sources()
        self.assert_failure(self.source_report(), 'OCR文件缺失或为空：' + relative)

    def test_source_manifest_must_cover_all_staging_files(self):
        write_file(self.stage, 'unrecorded.py', b'unrecorded')
        self.assert_failure(self.source_report(), '构建输入清单不完整或包含重复路径')

    def test_static_cli_finishes_without_window_calls(self):
        inspect_sources = artifact.inspect_sources
        with patch.object(sys, 'argv', ['check_desktop_artifact', '--build', str(self.root)]), \
                patch.object(artifact, 'inspect_sources', side_effect=lambda build, **kwargs:
                             inspect_sources(build, self.project, **kwargs)), \
                patch.object(artifact, 'window_smoke') as window, \
                patch.object(artifact, 'check_data_roots') as data_roots, redirect_stdout(io.StringIO()):
            self.assertEqual(artifact.main(), 0)
        window.assert_not_called()
        data_roots.assert_not_called()
        report = json.loads((self.root / 'verification.json').read_text(encoding='utf-8'))
        self.assertTrue(report['ok'], report)
        self.assertTrue(report['sources']['ok'], report)


if __name__ == '__main__':
    unittest.main()
