"""手动验收用 Ctrl+C 退出，自动验收由父进程关闭输入流结束。"""
import logging
import os
import sys
import threading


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
