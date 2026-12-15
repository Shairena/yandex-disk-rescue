"""Portable Windows releases from this project's public GitHub repository."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import urllib.request
from urllib.parse import urlsplit
import zipfile

PRODUCT_NAME = 'YandexDiskRescue'
REPO = 'Shairena/yandex-disk-rescue'
KEEPER = PRODUCT_NAME == 'ContextKeeper'
PAGE = 'https://github.com/' + REPO + '/releases'
API = 'https://api.github.com/repos/' + REPO + '/releases?per_page=30'
GUI = PRODUCT_NAME + '.exe'
MCP = PRODUCT_NAME + ('Hook.exe' if KEEPER else 'MCP.exe')
BRIDGE = 'ContextKeeperBridge.exe'
BINARIES = {GUI, MCP} | ({BRIDGE} if KEEPER else set())
LICENSES = {'licenses/PYTHON-LICENSE.txt', 'licenses/TCL-TK-LICENSE.txt', 'licenses/PYINSTALLER-COPYING.txt'}
FILES = BINARIES | LICENSES | {'LICENSE', 'README.md', 'PUBLIC_REVIEW.md', 'release-manifest.json'}
if KEEPER:
    FILES |= {'REFERENCE-LICENSE.txt', 'LINUX.md', 'VM_HANDOFF.md', 'licenses/DOTNET-LICENSE.txt',
              'licenses/DOTNET-THIRD-PARTY-NOTICES.txt', 'licenses/ZSTANDARD-LICENSE'}
else:
    FILES |= {'LIVE_VALIDATION.md', 'MCP.md', 'REFRESH.md', 'THIRD_PARTY.md'}
LIMIT = 160 * 1024 * 1024


def numbers(version):
    if not re.fullmatch(r'[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}', version):
        raise ValueError('Неизвестный формат версии.')
    return tuple(map(int, version.split('.')))


def candidate(releases, current):
    best = None
    latest = numbers(current)
    for release in releases:
        if release.get('draft') or (KEEPER and release.get('prerelease')):
            continue
        tag = release.get('tag_name', '')
        if not re.fullmatch(r'v[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}', tag):
            continue
        version = tag[1:]
        if numbers(version) <= latest:
            continue
        filename = f'{PRODUCT_NAME}-{version}-win-x64.zip'
        matches = [a for a in release.get('assets', []) if a.get('name') == filename and a.get('state') == 'uploaded']
        if len(matches) != 1:
            continue
        asset = matches[0]
        size = asset.get('size')
        digest = asset.get('digest') or ''
        if type(size) is not int or not 0 < size <= LIMIT or not re.fullmatch(r'sha256:[a-f0-9]{64}', digest):
            continue
        latest = numbers(version)
        best = dict(version=version, size=size, sha=digest[7:], preview=bool(release.get('prerelease')),
                    notes=(release.get('body') or '')[:12000])
    return best


class GitHubRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urlsplit(newurl)
        if parsed.scheme != 'https' or parsed.netloc not in (
                'github.com', 'release-assets.githubusercontent.com', 'objects.githubusercontent.com'):
            raise ValueError('Непредвиденное перенаправление GitHub.')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def windows_request(curl, url, headers):
    """Use Windows certificate validation with the OS-supplied curl, no user config."""
    import io
    from email.parser import BytesParser
    with tempfile.TemporaryDirectory(prefix='release-http-') as tmp:
        head = Path(tmp) / 'headers'
        command = [str(curl), '-q', '--silent', '--fail', '--location', '--max-redirs', '4',
                   '--proto', '=https', '--proto-redir', '=https', '--max-time', '45',
                   '--max-filesize', '2097152', '--dump-header', str(head),
                   '--user-agent', PRODUCT_NAME + '-updates',
                   '--write-out', r'\n%{http_code}\t%{url_effective}']
        for key, value in headers.items():
            command.extend(['--header', f'{key}: {value}'])
        reply = subprocess.run([*command, url], capture_output=True, timeout=50,
                               creationflags=subprocess.CREATE_NO_WINDOW)
        if reply.returncode:
            raise OSError(f'Не удалось скачать данные GitHub (curl {reply.returncode}).')
        data, line = reply.stdout.rsplit(b'\n', 1)
        status, final = line.decode('utf-8').split('\t', 1)
        parsed = urlsplit(final)
        if (status not in ('200', '206') or parsed.scheme != 'https'
                or parsed.netloc not in ('api.github.com', 'github.com',
                                         'release-assets.githubusercontent.com', 'objects.githubusercontent.com')
                or len(data) > 2097152):
            raise ValueError('Неожиданный ответ GitHub.')
        block = head.read_bytes().replace(b'\r\n', b'\n').strip().split(b'\n\n')[-1]
        response = io.BytesIO(data)
        response.status = int(status)
        response.headers = BytesParser().parsebytes(block.split(b'\n', 1)[-1])
        return response


def request(url, **headers):
    if os.name == 'nt':
        curl = Path(os.environ['SystemRoot']) / 'System32' / 'curl.exe'
        if curl.is_file():
            return windows_request(curl, url, headers)
    req = urllib.request.Request(url, headers={'User-Agent': PRODUCT_NAME + '-updates', **headers})
    return urllib.request.build_opener(GitHubRedirect()).open(req, timeout=30)


def latest_release(current):
    with request(API, Accept='application/vnd.github+json') as response:
        payload = response.read(2_000_001)
    if len(payload) > 2_000_000:
        raise ValueError('Ответ GitHub слишком велик.')
    releases = json.loads(payload)
    if not isinstance(releases, list):
        raise ValueError('Нет списка выпусков.')
    return candidate(releases, current)


def download(release, dest, progress, cancelled):
    version = release['version']
    numbers(version)
    url = f'{PAGE}/download/v{version}/{PRODUCT_NAME}-{version}-win-x64.zip'
    size = release['size']
    digest = hashlib.sha256()
    start = 0
    with dest.open('xb') as file:
        while start < size:
            if cancelled.is_set():
                raise InterruptedError('Загрузка отменена.')
            end = min(start + 2 * 1024 * 1024, size) - 1
            with request(url, Range=f'bytes={start}-{end}') as response:
                if response.status == 200 and start == 0:
                    end = size - 1
                elif response.status != 206 or response.headers.get('Content-Range') != f'bytes {start}-{end}/{size}':
                    raise ValueError('GitHub вернул другую часть архива.')
                while start <= end:
                    if cancelled.is_set():
                        raise InterruptedError('Загрузка отменена.')
                    block = response.read(min(131072, end - start + 1))
                    if not block:
                        raise ValueError('Архив скачан не полностью.')
                    digest.update(block)
                    file.write(block)
                    start += len(block)
                    progress(f'Загрузка  {start * 100 // size}%')
                if response.read(1):
                    raise ValueError('Размер загрузки отличается от заявленного.')
    if digest.hexdigest() != release['sha']:
        raise ValueError('SHA-256 загрузки не совпадает с данными GitHub.')


def sha(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def verify(root, version):
    manifest = json.loads((root / 'release-manifest.json').read_bytes())
    if manifest.get('version') != version:
        raise ValueError('Версия пакета отличается от ожидаемой.')
    files = manifest['files'] if KEEPER else {e['name']: e for e in
            (manifest['executable'], manifest['mcp_executable'])}
    for name in BINARIES:
        path = root / name
        if not path.is_file() or path.resolve() != path or sha(path) != files[name]['sha256']:
            raise ValueError('Файл программы отличается от манифеста: ' + name)


def unpack(archive, dest, version):
    with zipfile.ZipFile(archive) as z:
        if (len(z.infolist()) != len(FILES) or set(z.namelist()) != FILES
                or sum(m.file_size for m in z.infolist()) > 3 * LIMIT):
            raise ValueError('Состав пакета изменился. Откройте страницу выпуска.')
        for item in z.infolist():
            if stat.S_ISLNK(item.external_attr >> 16) or item.flag_bits & 1:
                raise ValueError('Недопустимый элемент в пакете.')
            path = dest / item.filename
            path.parent.mkdir(parents=True, exist_ok=True)
            with z.open(item) as src, path.open('xb') as out:
                shutil.copyfileobj(src, out)
    verify(dest, version)


def smoke(root, version, scratch):
    """Run only isolated startup checks without real data or update checks."""
    home, data = scratch / 'home', scratch / 'state'
    home.mkdir()
    args = ['--codex-home', str(home), '--data', str(data)] if KEEPER else ['--state', str(data)]
    env = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT='1', CODEX_HOME=str(home))
    opts = dict(cwd=scratch, capture_output=True, timeout=60, env=env,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), check=True)
    subprocess.run([root / GUI, '--smoke-ui' if KEEPER else '--ui-smoke', *args], **opts)
    result = subprocess.run([root / MCP, '--mcp-management' if KEEPER else '--mcp', *args],
        input=b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}\n', **opts)
    if json.loads(result.stdout)['result']['serverInfo']['version'] != version:
        raise ValueError('Проверка версии MCP не прошла.')


def replace_checked(root, stage, current, version, progress):
    """Swap only known files. Keep the prior files until the startup check succeeds."""
    if numbers(version) <= numbers(current):
        raise ValueError('Нужна более новая версия.')
    staged = stage / 'new'
    old = stage / 'previous'
    verify(staged, version)
    verify(root, current)
    for name in FILES:
        path = root / name
        if (path.resolve() != path or path.is_symlink() or
                (path.exists() and not path.is_file())):
            raise ValueError('Необычный путь файла установки: ' + name)
    old.mkdir()
    changed = []
    try:
        # Keep the GUI and manifest until the other files have been published.
        for name in sorted(FILES - {GUI, 'release-manifest.json'}) + [GUI, 'release-manifest.json']:
            path = root / name
            backup = old / name
            path.parent.mkdir(exist_ok=True)
            backup.parent.mkdir(exist_ok=True)
            if path.exists():
                os.replace(path, backup)
            changed.append(name)
            os.replace(staged / name, path)
        progress('Проверка запуска…')
        verify(root, version)
        smoke(root, version, stage)
    except BaseException as error:
        failed = []
        for name in reversed(changed):
            try:
                backup = old / name
                if backup.exists():
                    os.replace(backup, root / name)
                else:
                    (root / name).unlink(missing_ok=True)
            except OSError:
                failed.append(name)
        if failed:
            raise RuntimeError(f'Не удалось полностью вернуть файлы. Сохранена копия:\n{old}') from error
        verify(root, current)
        shutil.rmtree(old, ignore_errors=True)
        raise RuntimeError('Установка отменена. Прежняя версия восстановлена.') from error
    # The caller always keeps a failed rollback directory. On success a locked
    # executable can remain until the old GUI or MCP process is closed.
    shutil.rmtree(old, ignore_errors=True)
    if old.exists():
        try:
            (stage / 'complete').write_text(version, encoding='ascii')
        except OSError:
            pass


def clean_retired(root):
    """Retry deletion only for known binaries from a completed upgrade."""
    for stage in root.glob('.update-' + PRODUCT_NAME + '-*/complete'):
        base = stage.parent
        old = base / 'previous'
        if base.resolve() != base or old.resolve() != old or not stage.is_file():
            continue
        try:
            if stage.is_symlink() or stage.stat().st_size > 32:
                continue
            numbers(stage.read_text('ascii'))
            for filename in BINARIES:
                path = old / filename
                if path.is_file() and path.resolve() == path:
                    path.unlink()
            if old.exists():
                old.rmdir()
            stage.unlink()
            base.rmdir()
        except (OSError, ValueError):
            pass


def install(root, current, selected, progress, cancelled):
    import msvcrt
    root = Path(root).resolve()
    with (root / '.update.lock').open('a+b') as gate:
        gate.seek(0)
        msvcrt.locking(gate.fileno(), msvcrt.LK_NBLCK, 1)
        clean_retired(root)
        verify(root, current)
        progress('Проверка выпуска…')
        release = latest_release(current)
        if not release or release != selected:
            raise ValueError('Выпуск изменился. Обновите список версий.')
        if cancelled.is_set():
            raise InterruptedError('Загрузка отменена.')
        if shutil.disk_usage(root).free < release['size'] + 3 * LIMIT:
            raise ValueError('Недостаточно места для проверки и отката.')
        stage = Path(tempfile.mkdtemp(prefix='.update-' + PRODUCT_NAME + '-', dir=root))
        try:
            archive = stage / 'release.zip'
            download(release, archive, progress, cancelled)
            progress('Проверка пакета…')
            unpack(archive, stage / 'new', release['version'])
            archive.unlink()
            if cancelled.is_set():
                raise InterruptedError('Загрузка отменена.')
            progress('Установка…')
            replace_checked(root, stage, current, release['version'], progress)
        finally:
            if not (stage / 'previous').exists():
                shutil.rmtree(stage, ignore_errors=True)
            elif (stage / 'complete').is_file():
                for part in ('home', 'state', 'new'):
                    shutil.rmtree(stage / part, ignore_errors=True)
