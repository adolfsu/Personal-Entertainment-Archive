"""手动验收用 Ctrl+C 退出，自动验收由父进程关闭输入流结束。"""
from contextlib import contextmanager
import logging
import os
from pathlib import Path
import sys
import tempfile
import threading


@contextmanager
def isolated_providers():
    """导入 server 前清除真实令牌。自动验收仅沿用独立临时根下的 config。"""
    os.environ.pop('PEA_TMDB_READ_TOKEN', None)
    parent = Path(tempfile.gettempdir()).resolve()
    config = parent / 'config'
    if (os.environ.get('PEA_PROVIDER_CONFIG_DIR') == str(config)
            and config.resolve() == config and config.is_dir()):
        parent = config
    with tempfile.TemporaryDirectory(prefix='grdag-providers-', dir=parent) as folder:
        os.environ['PEA_PROVIDER_CONFIG_DIR'] = folder
        yield


def serve(httpd):
    if os.environ.get('PEA_BROWSER_AUTOMATED'):
        def stop_on_eof():
            sys.stdin.read()
            httpd.shutdown()

        threading.Thread(target=stop_on_eof, daemon=True).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        logging.shutdown()
