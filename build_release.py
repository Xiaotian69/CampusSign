"""CxSign 发行包构建脚本。

用法：python build_release.py

流程：
1. 用 PyInstaller 按 CxSign.spec 打包出单个 CxSign.exe（核心代码完全共用）。
2. 组装 SCUFE / Generic 两个发行目录（仅 config.json 的 edition 不同）。
3. 打包成 zip，并生成 RELEASE_CONTENTS_*.txt 内容清单供检查。
"""
import json
import argparse
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from importlib.metadata import distribution
from app_config import APP_VERSION, CONTACT_EMAIL, REPO_URL

ROOT = Path(__file__).resolve().parent
VERSION = APP_VERSION
DIST = ROOT / 'dist'
RELEASE = ROOT / 'release'

EDITIONS = {
    'SCUFE': {'edition': 'scufe', 'dev_mode': False},
    'Generic': {'edition': 'generic', 'dev_mode': False},
}


def build_exe():
    env = dict(os.environ, PYINSTALLER_CONFIG_DIR=str(ROOT / 'build' / 'pyinstaller-cache'))
    subprocess.run(
        [sys.executable, '-m', 'PyInstaller', 'CxSign.spec', '--noconfirm', '--clean'],
        cwd=ROOT, check=True, env=env,
    )
    exe = DIST / 'CxSign.exe'
    if not exe.exists():
        raise RuntimeError('打包失败：未找到 dist/CxSign.exe')
    return exe


def assemble(exe):
    # Never remove an earlier package or a user's saved configuration.
    if not RELEASE.resolve().is_relative_to(ROOT.resolve()):
        raise ValueError('发行目录必须位于项目目录内')
    for name in EDITIONS:
        for suffix in ('', '.zip'):
            if (RELEASE / f'CxSign-v{VERSION}-{name}{suffix}').exists():
                raise FileExistsError('目标发行包已存在，请使用新的 --output 目录')
    for name, config in EDITIONS.items():
        folder = RELEASE / f'CxSign-v{VERSION}-{name}'
        folder.mkdir(parents=True)

        shutil.copy(exe, folder / 'CxSign.exe')
        (folder / 'config.json').write_text(
            json.dumps(config, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        shutil.copy(ROOT / 'user.example.json', folder / 'user.example.json')
        (folder / 'README.md').write_text(
            f'# CxSign v{VERSION} — {name} Edition\n\n'
            '解压到可写目录，双击 CxSign.exe 启动，无需安装 Python。\n\n'
            '首次使用阅读用户须知，添加自己的账号和地点；选择账号后点“刷新课程”选择课程（也可手动输入完整课程名），可先“仅查询”，再执行“查询并签到”。\n\n'
            '添加地点可用“搜索添加地点 → 地图选点”：在百度地图网页搜到楼、放大到最大并居中后复制网址粘贴即可，无需注册。\n\n'
            'SCUFE 内置山财地点和资料入口；Generic 初始地点为空。两个版本均支持自定义地点。\n\n'
            'U校园学习：登录 U校园 → 选择一本课程 → 保留默认“仅学习必修内容”并设置时长开始；可取消勾选学习全部内容。在“高级设置”最上方填写 DeepSeek API Key，接口地址和模型已预填。Key 只在本次打开期间使用。题目已做完时点“只学时长”，不再答题或提交，已完成内容继续停留到本次预算结束。\n\n'
            'U校园可使用本机 Chrome、Edge 或已安装的 Playwright Chromium；无需另装 Python。\n\n'
            '升级时把旧版的 user.json、locations.local.json、ui.local.json、course-data/、unipus-data/ 中需要的数据复制到新版目录，保留账号、登录数据和进度。\n\n'
            '账号以明文保存在本机，登录凭据仅用于学习通请求。请勿分享包含个人配置的程序目录。\n\n'
            '签到功能支持位置签到；课程学习使用独立浏览器进程。接口或网络变化可能影响功能，结果请在学习通核对。\n\n'
            '课程引擎保留来源的非商业许可，详见 licenses/course-engine-LICENSE.txt 和 docs/COURSE_LEARNING.md。\n\n'
            '[使用教程](docs/USER_GUIDE.md) · [隐私说明](docs/PRIVACY.md) · [免责声明](docs/DISCLAIMER.md)\n\n'
            f'反馈：{REPO_URL}/issues · {CONTACT_EMAIL}\n\n'
            '反馈时请勿发送账号、密码、Cookie、Token、学号或私人配置。\n', encoding='utf-8')
        for filename in ('LICENSE', 'THIRD_PARTY_NOTICES.md', 'CHANGELOG.md', f'RELEASE_NOTES_v{VERSION}.md'):
            shutil.copy(ROOT / filename, folder / filename)
        (folder / 'docs').mkdir()
        for filename in ('USER_GUIDE.md', 'PRIVACY.md', 'DISCLAIMER.md', 'COURSE_LEARNING.md', 'UNIPUS.md'):
            shutil.copy(ROOT / 'docs' / filename, folder / 'docs' / filename)
        (folder / 'screenshots').mkdir()
        for filename in ('unipus_generic.png', 'unipus_deepseek_settings.png'):
            shutil.copy(ROOT / 'screenshots' / filename, folder / 'screenshots' / filename)
        licenses = folder / 'licenses'
        licenses.mkdir()
        shutil.copy(ROOT / 'third_party/course_engine/LICENSE', licenses / 'course-engine-LICENSE.txt')
        runtime = ('aiohttp', 'aiohappyeyeballs', 'aiosignal', 'attrs', 'beautifulsoup4',
                   'frozenlist', 'idna', 'lxml', 'multidict', 'propcache', 'soupsieve',
                   'typing_extensions', 'yarl', 'packaging', 'setuptools', 'pyinstaller')
        from importlib.metadata import PackageNotFoundError
        extras = ('selenium', 'colorama', 'fonttools', 'openai', 'httpx', 'httpcore',
                  'pydantic', 'pydantic_core', 'anyio', 'sniffio', 'distro', 'jiter',
                  'tqdm', 'trio', 'trio-websocket', 'urllib3', 'websocket-client',
                  'certifi', 'wsproto', 'h11', 'outcome', 'sortedcontainers', 'pysocks',
                  'httpx2', 'httpcore2', 'annotated-types', 'typing-inspection', 'cffi',
                  'pycparser', 'truststore', 'playwright', 'greenlet', 'pyee')
        for package in runtime + extras:
            try:
                dist = distribution(package)
            except PackageNotFoundError:
                if package in runtime:
                    raise
                continue
            for file in dist.files or ():
                if any(word in file.name.lower() for word in ('license', 'copying', 'notice')) and not file.name.endswith(('.py', '.pyc')):
                    source = Path(dist.locate_file(file))
                    if source.is_file():
                        destination = licenses / package / str(file).replace('..', '_')
                        destination.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy(source, destination)
        python_license = Path(sys.base_prefix) / 'LICENSE.txt'
        if not python_license.is_file():
            raise FileNotFoundError('缺少 Python 运行时许可证')
        shutil.copy(python_license, licenses / 'PYTHON-LICENSE.txt')

        zip_path = RELEASE / f'CxSign-v{VERSION}-{name}.zip'
        with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zf:
            for f in sorted(folder.rglob('*')):
                if f.is_file():
                    zf.write(f, f.relative_to(RELEASE))

        contents = [str(p.relative_to(folder)) for p in sorted(folder.rglob('*')) if p.is_file()]
        (RELEASE / f'RELEASE_CONTENTS_{name.upper()}.txt').write_text(
            '\n'.join(contents) + '\n', encoding='utf-8')

    print('构建完成：')
    for name in EDITIONS:
        print(f'  {RELEASE / f"CxSign-v{VERSION}-{name}.zip"}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', default='release', help='项目内的新发行目录（保留已有包）')
    args = parser.parse_args()
    RELEASE = (ROOT / args.output).resolve()
    if not RELEASE.is_relative_to(ROOT):
        parser.error('output 必须位于项目目录内')
    exe = build_exe()
    assemble(exe)
