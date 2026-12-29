import os
from pathlib import Path
import shutil
import subprocess
import sys
import venv
import zipfile

import pytest


ROOT = Path(__file__).resolve().parents[1]
GIT = shutil.which('git')
pytestmark = pytest.mark.skipif(
    sys.platform != 'win32' or not GIT, reason='Windows updater with a local Git remote'
)


def git(root, *args):
    return subprocess.run(
        [GIT, '-C', str(root), *args], check=True, capture_output=True,
        text=True, encoding='utf-8', timeout=30,
    ).stdout.strip()


def update(bundle, *args):
    return subprocess.run(
        [os.environ['ComSpec'], '/d', '/c', 'update.cmd', '-NoPause', *map(str, args)],
        cwd=bundle, capture_output=True, text=True, errors='replace', timeout=75,
    )


def assert_success(result):
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.fixture
def distribution(tmp_path):
    remote = tmp_path / 'public source'
    remote.mkdir()
    git(remote, 'init', '-b', 'master')
    git(remote, 'config', 'user.name', 'Update fixture')
    git(remote, 'config', 'user.email', 'update@example.invalid')
    git(remote, 'config', 'core.autocrlf', 'false')
    (remote / 'scripts').mkdir()
    (remote / 'backend').mkdir()
    (remote / 'install.cmd').write_text('@echo off\n', encoding='ascii')
    (remote / 'scripts/launch.ps1').write_text('# Legacy launcher\n', encoding='ascii')
    (remote / 'backend/server.py').write_text('# Legacy source\n', encoding='ascii')
    (remote / 'obsolete.txt').write_text('Old tracked file\n', encoding='ascii')
    shutil.copyfile(ROOT / '.gitignore', remote / '.gitignore')
    git(remote, 'add', '.')
    git(remote, 'commit', '-m', 'ZIP release')
    baseline = git(remote, 'rev-parse', 'HEAD')
    archive = tmp_path / 'original checkout.zip'
    git(remote, 'archive', '--format=zip', '--output', str(archive), 'HEAD')
    checkout = tmp_path / '이전 설치'
    with zipfile.ZipFile(archive) as zipped:
        zipped.extractall(checkout)
    originals = {
        '.env': b'EXAMPLE=test\n',
        '.runtime/infox-work-pc-auto-send.disabled': b'',
        'outputs/example/metadata.json': b'{"job": "prior job"}',
        '.venv/pyvenv.cfg': b'existing venv',
        '.tools/node/marker': b'existing node',
    }
    for relative, data in originals.items():
        path = checkout / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    # Point the released updater at an isolated remote. Both Git and cmd.exe run for real.
    bundle = tmp_path / 'bootstrap files'
    (bundle / 'scripts').mkdir(parents=True)
    for relative in ('update.cmd', 'scripts/project-git.ps1'):
        shutil.copyfile(ROOT / relative, bundle / relative)
    updater = (ROOT / 'scripts/update.ps1').read_text(encoding='utf-8-sig')
    updater = updater.replace('https://github.com/vivavida1225/SummaryToVideo.git', remote.as_uri())
    (bundle / 'scripts/update.ps1').write_text(updater, encoding='utf-8-sig')
    shutil.copytree(bundle, remote, dirs_exist_ok=True)
    (remote / 'scripts/launch.ps1').write_text(
        "param([switch]$InstallOnly, [switch]$NoBrowser, [switch]$NoDialog)\n"
        "if (-not ($InstallOnly -and $NoBrowser -and $NoDialog)) { throw 'Wrong launcher mode' }\n"
        ". (Join-Path $PSScriptRoot 'project-git.ps1')\n"
        "$root = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))\n"
        "$mutex = Enter-ProjectLock $root ([TimeSpan]::Zero)\n"
        "try {\n"
        "    if (Test-Path (Join-Path $root '.runtime/fail-prepare')) { exit 1 }\n"
        "    Add-Content (Join-Path $root '.runtime/preparation-runs') 'prepared'\n"
        "} finally { $mutex.ReleaseMutex(); $mutex.Dispose() }\n",
        encoding='ascii',
    )
    (remote / 'obsolete.txt').unlink()
    (remote / 'new-source.txt').write_text('Current source\n', encoding='ascii')
    git(remote, 'add', '-A')
    git(remote, 'commit', '-m', 'Release updater')
    return remote, bundle, checkout, archive, baseline, originals


def test_zip_migrates_in_place_and_retries_preparation_after_later_update(distribution):
    remote, bundle, checkout, archive, _, originals = distribution
    assert_success(update(bundle, '-ProjectFolder', checkout, '-SourceZip', archive))
    assert git(checkout, 'rev-parse', 'HEAD') == git(remote, 'rev-parse', 'HEAD')
    assert git(checkout, 'rev-parse', '--abbrev-ref', '@{upstream}') == 'origin/master'
    assert not (checkout / 'obsolete.txt').exists()
    assert (checkout / 'new-source.txt').read_text() == 'Current source\n'

    entry_point = remote / 'update.cmd'
    entry_point.write_text(
        entry_point.read_text(encoding='ascii').replace('@echo off', '@echo off\nrem Updated entry point'),
        encoding='ascii',
    )
    git(remote, 'commit', '-am', 'Update the running CMD entry point')
    failure_marker = checkout / '.runtime/fail-prepare'
    failure_marker.touch()
    result = update(checkout)
    assert result.returncode == 1, result.stdout + result.stderr
    assert git(checkout, 'rev-parse', 'HEAD') == git(remote, 'rev-parse', 'HEAD')
    failure_marker.unlink()
    assert_success(update(checkout))
    assert (checkout / '.runtime/preparation-runs').read_text().splitlines() == ['prepared', 'prepared']
    assert git(checkout, 'status', '--porcelain') == ''
    assert not (checkout / '.runtime/server.json').exists()
    for relative, data in originals.items():
        assert (checkout / relative).read_bytes() == data


def test_bootstrap_rejects_zip_modifications_then_accepts_explicit_commit(distribution):
    _, bundle, checkout, _, baseline, _ = distribution
    source = checkout / 'backend/server.py'
    original = source.read_bytes()
    source.write_bytes(b'# Local edit\n')
    result = update(bundle, '-ProjectFolder', checkout, '-SourceCommit', baseline)
    assert result.returncode == 1
    assert not (checkout / '.git').exists()
    assert source.read_bytes() == b'# Local edit\n'
    source.write_bytes(original)
    assert_success(update(bundle, '-ProjectFolder', checkout, '-SourceCommit', baseline))


def test_bootstrap_refuses_unconfirmed_server_state(distribution):
    _, bundle, checkout, _, baseline, _ = distribution
    state = checkout / '.runtime/server.json'
    state.write_bytes(b'incomplete server record')
    result = update(bundle, '-ProjectFolder', checkout, '-SourceCommit', baseline)
    assert result.returncode == 1
    assert not (checkout / '.git').exists()
    assert not (checkout / '.runtime/update.log').exists()
    assert state.read_bytes() == b'incomplete server record'


def test_bootstrap_refuses_active_project_process_without_state_file(distribution):
    _, bundle, checkout, _, baseline, _ = distribution
    venv.EnvBuilder(with_pip=False).create(checkout / '.venv')
    source = checkout / 'backend/server.py'
    original = source.read_bytes()
    source.write_text(
        'from pathlib import Path\nimport time\nprint("ready", flush=True)\n'
        'deadline = time.monotonic() + 60\n'
        'while time.monotonic() < deadline and not Path(".runtime/stop-test-server").exists():\n'
        '    time.sleep(0.1)\n',
        encoding='ascii',
    )
    process = subprocess.Popen(
        [checkout / '.venv/Scripts/python.exe', '-m', 'backend.server'],
        cwd=checkout, stdout=subprocess.PIPE, text=True, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    try:
        assert process.stdout.readline().strip() == 'ready'
        source.write_bytes(original)
        assert update(bundle, '-ProjectFolder', checkout, '-SourceCommit', baseline).returncode == 1
        assert not (checkout / '.git').exists()
        assert not (checkout / '.runtime/update.log').exists()
        assert process.poll() is None
    finally:
        (checkout / '.runtime/stop-test-server').touch()
        process.wait(timeout=15)
        process.stdout.close()


def test_update_rejects_ignored_collisions_and_local_commits(distribution):
    remote, bundle, checkout, _, baseline, _ = distribution
    assert_success(update(bundle, '-ProjectFolder', checkout, '-SourceCommit', baseline))
    old_head = git(checkout, 'rev-parse', 'HEAD')
    excludes_path = checkout / '.git/info/exclude'
    excludes_path.parent.mkdir(exist_ok=True)
    with excludes_path.open('a', encoding='ascii') as excludes:
        excludes.write('\ncollision.txt\n')
    (checkout / 'collision.txt').write_text('Do not overwrite', encoding='ascii')
    (remote / 'collision.txt').write_text('New tracked file', encoding='ascii')
    git(remote, 'add', 'collision.txt')
    git(remote, 'commit', '-m', 'Introduce colliding path')
    assert update(checkout).returncode == 1
    assert (checkout / 'collision.txt').read_text() == 'Do not overwrite'
    assert git(checkout, 'rev-parse', 'HEAD') == old_head
    (checkout / 'collision.txt').unlink()

    (checkout / 'local.txt').write_text('Local commit', encoding='ascii')
    git(checkout, 'add', 'local.txt')
    git(checkout, '-c', 'user.name=Local', '-c', 'user.email=local@example.invalid', 'commit', '-m', 'Local commit')
    local_head = git(checkout, 'rev-parse', 'HEAD')
    assert update(checkout).returncode == 1
    assert git(checkout, 'rev-parse', 'HEAD') == local_head
    assert (checkout / 'local.txt').read_text() == 'Local commit'
