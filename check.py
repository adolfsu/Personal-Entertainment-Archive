"""在项目根目录运行 python -B check.py，任一检查失败时返回非零退出码。"""
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parent
PYTHON = [sys.executable, '-X', 'utf8', '-B']


def compile_sources():
    files = sorted(path for folder in (ROOT, ROOT / 'archive_core', ROOT / 'tests')
                   for path in folder.glob('*.py'))
    for path in files:
        compile(path.read_bytes(), str(path.relative_to(ROOT)), 'exec')
    return f'{len(files)} 个文件'


def run(command, env, summary=None):
    result = subprocess.run(command, cwd=ROOT, env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, encoding='utf-8', errors='replace')
    output = result.stdout.strip()
    if result.returncode:
        print(output, flush=True)
        raise RuntimeError(f'退出码 {result.returncode}')
    if summary:
        count = re.search(summary, output, re.MULTILINE)
        if not count or int(count[1]) == 0:
            raise RuntimeError('未发现测试结果，请核对测试入口和运行环境')
        return f'{count[1]} 项'
    return output


def main():
    results = []
    with tempfile.TemporaryDirectory(prefix='pea-check-') as tmp:
        env = os.environ.copy()
        env.pop('PEA_TMDB_READ_TOKEN', None)
        env.update(GRDAG_BASE_DIR=str(Path(tmp) / 'app'), PEA_PROVIDER_CONFIG_DIR=str(Path(tmp) / 'config'),
                   GRDAG_PORT='0', GRDAG_SKIP_PROXY_DETECT='1', GRDAG_NO_BROWSER='1')
        frontend = sorted(str(path) for path in (ROOT / 'tests').glob('frontend-*.test.cjs'))
        checks = [
            ('版本一致性', lambda: run(PYTHON + ['update_release.py', 'check-version'], env)),
            ('Python 编译', compile_sources),
            ('后端测试', lambda: run(PYTHON + ['-m', 'unittest', 'discover', '-s', 'tests'], env, r'^Ran (\d+) tests?')),
            ('前端测试', lambda: run(['node', '--test', '--test-reporter=tap', *frontend], env, r'^# pass (\d+)')),
        ]
        for name, check in checks:
            print(f'正在检查 {name}…', flush=True)
            try:
                if name == '前端测试' and not frontend:
                    raise RuntimeError('找不到 tests/frontend-*.test.cjs')
                results.append((name, True, check()))
            except (OSError, SyntaxError, ValueError, RuntimeError) as exc:
                results.append((name, False, str(exc)))
    print('\n检查汇总')
    for name, ok, detail in results:
        print(f"[{'通过' if ok else '失败'}] {name}  {detail}")
    failed = sum(not ok for _, ok, _ in results)
    print(f'共 {len(results)} 项检查，{len(results) - failed} 项通过，{failed} 项失败')
    return int(failed > 0)


if __name__ == '__main__':
    if sys.platform == 'win32' and not sys.stdout.isatty():
        sys.stdout.reconfigure(encoding='utf-8')
    sys.exit(main())
