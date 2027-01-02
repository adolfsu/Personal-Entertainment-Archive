"""临时浏览器验收服务。运行后访问打印的网址；Ctrl+C 清理退出。"""
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
from urllib.parse import parse_qs, urlsplit

from browser_support import isolated_providers, serve

ROOT = Path(__file__).resolve().parent.parent

def offline_sources(server, scenario, base):
    # 保留真实类别分派、批内共享、解析及入库，只替换最底层传输。
    def request(url, **_options):
        parts = urlsplit(url)
        if parts.hostname not in ('movie.douban.com', 'book.douban.com') or parts.path != '/j/subject_suggest':
            raise AssertionError('未预期的资料请求')
        keyword = parse_qs(parts.query)['q'][0]
        if keyword == '模拟超时':
            raise TimeoutError()
        if keyword == '加地秀树' and parts.hostname == 'movie.douban.com':
            return [{'id': '9000' + year, 'title': '加地秀树', 'year': year,
                     'url': 'https://movie.douban.com/subject/9000' + year + '/'} for year in ('2016', '2017')]
        if keyword == '图书回填' and parts.hostname == 'book.douban.com':
            return [{'id': '90210', 'title': '候选书名', 'year': '2024', 'url': 'https://book.douban.com/subject/90210/'}]
        return []

    def detail(url, **_options):
        if url != 'https://book.douban.com/subject/90210/':
            raise AssertionError('未预期的详情请求')
        html = '<div class="intro">合成简介</div><div id="info">作者：甲</div><b property="v:average">8.5</b>'
        return 200, html.encode(), url, 0

    def tmdb(url, headers, timeout):
        path = urlsplit(url).path
        if path == '/3/configuration':
            return {'images': {}}
        if path not in ('/3/search/movie', '/3/search/tv', '/3/movie/101', '/3/tv/101'):
            raise AssertionError('未预期的 TMDB 请求')
        item = {'id': 101, 'overview': '合成详情', 'vote_count': 42, 'vote_average': 8.5}
        if 'movie' in path:
            item.update(title='同名演示', release_date='2016-01-01')
        else:
            item.update(name='同名演示', first_air_date='2017-01-01')
        return {'results': [item, item]} if '/search/' in path else item

    for category in server.CATEGORIES.values():
        category['sources'] = [s for s in category['sources'] if s == 'douban']
    server.http_json = request
    server.http_get = detail
    if scenario == 'checkTmdbApi':
        from archive_core import tmdb_api
        server._tmdb_client = tmdb_api.Client(base, transport=tmdb)


def upscale_fixture(server):
    """使用合成图；可选本机组件只读校验后复制到临时目录。"""
    from io import BytesIO
    from PIL import Image

    lib = server.load_library()
    for index, title in enumerate(('海上日出', '山间来信', '夏夜星河', '远方的灯塔')):
        image = Image.new('RGB', (512, 288), (40 + 14 * index, 95, 160))
        stream = BytesIO()
        image.save(stream, format='PNG')
        url = server.save_uploaded_immersive_image(stream.getvalue())['url']
        work = server.normalize_work(dict(title=title, category='movie'))
        work.update(immersiveBackgroundUrl=url, immersiveBackgroundUrls=[url])
        lib['works'].append(work)
    server.write_library(lib)
    component = os.environ.get('PEA_UPSCALE_COMPONENT')
    original_render = server.render_upscale
    if component:
        server.upscale_locations = lambda: [server.upscale_component(), Path(component)]
        process = server.run_upscale_process
        pwsh = Path(os.environ['LOCALAPPDATA']) / 'Microsoft/WindowsApps/pwsh.exe'

        def run(args, *params):
            if '-FinishUpscale' in args:
                args[0] = str(pwsh)
            process(args, *params)

        server.run_upscale_process = run
    else:
        server.prepare_upscale_component = lambda *args: None
        server.probe_upscale = lambda *args: time.sleep(0.6)

    def render(component_dir, stage, raw, row, target, check):
        # 1080 走完整放大流程；另两档用于验证静音和指定位置故障。
        if component and target != 1440 and target != 2160:
            return original_render(component_dir, stage, raw, row, target, check)
        time.sleep(0.55)
        check()
        if target == 2160 and row['title'] == '山间来信':
            raise ValueError('模拟上游异常 ' + str(stage))
        output = BytesIO()
        with Image.open(BytesIO(raw)) as source:
            source.resize((round(source.width * target / source.height), target)).save(output, format='PNG')
        return output.getvalue(), '.png'

    server.render_upscale = render


with tempfile.TemporaryDirectory(prefix='grdag-phase1-ui-') as temporary, isolated_providers():
    os.environ['GRDAG_BASE_DIR'] = temporary
    os.environ['GRDAG_SKIP_PROXY_DETECT'] = '1'
    sys.path.insert(0, str(ROOT))
    shutil.copytree(ROOT / 'web', Path(temporary) / 'web')
    shutil.copyfile(Path(__file__).with_name('phase1-browser.html'), Path(temporary) / 'web/phase1-browser.html')
    (Path(temporary) / 'VERSION').write_text((ROOT / 'VERSION').read_text(), encoding='utf-8')
    import server
    server.SIBLING_BACKUP_DIR = str(Path(temporary) / 'clear-backups')
    if os.environ.get('PEA_SOURCE_FIXTURE'):
        offline_sources(server, os.environ['PEA_SOURCE_FIXTURE'], temporary)
    if os.environ.get('PEA_SEARCH_FIXTURE'):
        def fast(keyword, category):
            return [{'title': keyword + ' 快速结果', 'ref': {'source':'douban', 'id':'42'}}]

        def slow(keyword, category):
            time.sleep(1.5)
            return [{'title': keyword, 'ref': {'source':'bangumi', 'id':'1'}}]

        for category in server.CATEGORIES.values():
            category['sources'] = []
        server.CATEGORIES['book']['sources'] = ['douban']
        server.CATEGORIES['anime']['sources'] = ['bangumi']
        server.douban_search = fast
        server.bangumi_search = slow
    server.load_library()
    if os.environ.get('PEA_EXCHANGE_FIXTURE') == '1':
        from archive_core import jianguoyun
        import hashlib
        import json
        from unittest.mock import Mock

        # 仅此隔离进程内替换 DAV 传输，保留真实配置、导入和回执逻辑。
        jianguoyun.Client._request = Mock(side_effect=AssertionError('禁止真实 WebDAV 请求'))
        server._download_image = Mock(side_effect=server.ImageFailure('模拟封面下载失败'))
        raw = json.dumps(dict(protocolVersion=2, type='operation_bundle', baseRevision=server.library_revision(),
                              operations=[dict(op='create_work', work=dict(category='book', title='交换样书'),
                                               clientWorkKey='cw_book'),
                                          dict(op='append_experience', targetClientWorkKey='cw_book',
                                               date='2026-01-03', status='active', content='开卷'),
                                          dict(op='set_rating', targetClientWorkKey='cw_book', score=8.5)])).encode()
        name = 'operation_bundle_20261223_120000_000001_' + hashlib.sha256(raw).hexdigest()[:12] + '.json'
        exchange = Path(temporary) / 'test-exchange'
        inbox = exchange / 'from-assistant'
        outbox = exchange / 'from-local'
        inbox.mkdir(parents=True)
        (outbox / 'covers').mkdir(parents=True)
        (inbox / name).write_bytes(raw)
        jianguoyun.Client.ensure = Mock()
        jianguoyun.Client.list_bundles = Mock(side_effect=lambda: sorted(p.name for p in inbox.glob('*.json')))
        jianguoyun.Client.download = Mock(side_effect=lambda filename: (inbox / filename).read_bytes())
        jianguoyun.Client.upload = Mock(side_effect=lambda filename, data: (outbox / filename).write_bytes(data))
    httpd = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
    if os.environ.get('PEA_UPSCALE_FIXTURE') == '1':
        upscale_fixture(server)
        httpd.upscale = server.UpscaleJobs()
    print('http://127.0.0.1:'+str(httpd.server_port)+'/static/phase1-browser.html', flush=True)
    serve(httpd)
