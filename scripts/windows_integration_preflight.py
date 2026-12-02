"""Read-only preflight for the Windows PR #20/#21 integration checkout."""

import argparse
from importlib import metadata
import os
from pathlib import Path
import stat
import struct
import subprocess
import sys


BRANCH = 'verify/windows-html-records-local'
PARENTS = ('be8f509c0c8f36cf7bd0a2d4ff7424d83f6f74b8',
           'd42f473491fa39d9433da070cb88686b9b4c1e65')
TREE = 'd20b20f606a3dbd29b268287df750c1fdb04f823'
PROTECTED = (Path(r'E:\ai-blog-automation-live'), Path(r'E:\ai-blog-automation'))
CREDENTIAL_VARS = ('TAVILY_API_KEY', 'OPENAI_API_KEY', 'GOOGLE_APPLICATION_CREDENTIALS')
LEDGER = Path('data/private/tavily_budget_windows_integration.sqlite3')


class PreflightError(ValueError):
    pass


def check(condition, message):
    if not condition:
        raise PreflightError(message)


def overlaps(left, right):
    return left.is_relative_to(right) or right.is_relative_to(left)


def check_local_path(path):
    check(path.is_absolute() and not path.drive.startswith('\\\\'),
          'Use an absolute path on a local drive.')
    for part in (path, *path.parents):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        reparse = getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        check(not stat.S_ISLNK(info.st_mode) and not reparse,
              'Symlinks and Windows junctions/reparse points are not supported in test paths.')


def run(command, *, cwd, label, env=None):
    try:
        result = subprocess.run(command, cwd=cwd, env=env, capture_output=True,
                                text=True, encoding='utf-8', errors='replace', timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        raise PreflightError(label + ' could not run.') from None
    check(result.returncode == 0, label + ' failed.')
    return result.stdout.strip()


def check_git(root):
    git_env = {key: value for key, value in os.environ.items()
               if not key.upper().startswith('GIT_')}

    def git(*args):
        return run(['git', '--no-optional-locks', *args], cwd=root, env=git_env, label='Git check')

    check(Path(git('rev-parse', '--show-toplevel')).resolve() == root,
          'Run from the isolated repository root.')
    check(git('branch', '--show-current') == BRANCH, 'Unexpected verification branch.')
    head, *parents = git('rev-list', '--parents', '-1', 'HEAD').split()
    check(tuple(parents) == PARENTS and git('rev-parse', 'HEAD^{tree}') == TREE,
          'The integration parents or tracked tree do not match the verified revisions.')
    check(not git('status', '--porcelain=v1', '--untracked-files=normal'),
          'Use a clean verification checkout. Keep this script outside the checkout.')
    print('Git branch:', BRANCH)
    print('Git HEAD:', head)
    print('Git tree:', TREE)


def check_dependencies(root):
    mismatches = []
    for filename in ('requirements-migration.txt', 'requirements-blogger.txt'):
        for line in (root / filename).read_text(encoding='utf-8').splitlines():
            line = line.strip()
            if not line or line.startswith(('#', '-r ')):
                continue
            name, expected = line.split('==', 1)
            try:
                matches = metadata.version(name) == expected
            except metadata.PackageNotFoundError:
                matches = False
            if not matches:
                mismatches.append(name)
    check(not mismatches, 'Missing or mismatched pinned packages: ' + ', '.join(mismatches))
    python = [sys.executable, '-I', '-B', '-m']
    run([*python, 'pip', 'check'], cwd=root, label='pip check')
    run([*python, 'streamlit', 'version'], cwd=root, label='Streamlit CLI')
    print('Pinned packages, pip check and Streamlit CLI: OK')


def preflight(root, oauth_json):
    check(os.name == 'nt', 'Run this preflight on Windows.')
    check(sys.version_info[:2] == (3, 12) and struct.calcsize('P') == 8,
          'Use 64-bit Python 3.12.')
    check_local_path(root)
    root = root.resolve()
    protected = tuple(path.resolve() for path in PROTECTED)
    check(all(not overlaps(root, path) for path in protected),
          'The verification directory overlaps a protected project.')
    check_local_path(root / '.venv' / 'Scripts' / 'python.exe')
    check(sys.prefix != sys.base_prefix and Path(sys.prefix).resolve() == root / '.venv',
          r"Use the verification checkout's own .venv\Scripts\python.exe.")
    data = root / 'data'
    check_local_path(data)
    check(not data.exists() or (data.is_dir() and not any(data.iterdir())),
          'The initial data directory must be absent or empty.')
    check_git(root)

    for name in CREDENTIAL_VARS:
        print(name + ': ' + ('present' if os.environ.get(name) else 'absent'))
    check(not any(os.environ.get(name) for name in CREDENTIAL_VARS),
          'Clear service credentials in this PowerShell process before offline validation.')
    check(os.environ.get('TAVILY_ENABLE_NETWORK') == '0', 'Set TAVILY_ENABLE_NETWORK=0.')
    ledger = Path(os.environ.get('TAVILY_LEDGER_PATH', ''))
    check(ledger.is_absolute() and ledger.resolve() == root / LEDGER,
          'Set TAVILY_LEDGER_PATH to the dedicated test ledger in this checkout.')
    if oauth_json is not None:
        check_local_path(oauth_json)
        oauth_json = oauth_json.resolve()
        check(all(not overlaps(oauth_json, path) for path in (root, *protected)),
              'The optional OAuth file must be outside the verification and protected directories.')
        check(oauth_json.suffix.lower() == '.json' and oauth_json.is_file(),
              'The optional OAuth JSON file is unavailable.')
    print('OAuth JSON existence:', 'confirmed' if oauth_json is not None else 'not checked')
    print('Python:', sys.version.split()[0], '(64 bit)')
    print('Project:', root)
    print('Data directory:', data)
    print('Test ledger:', root / LEDGER)
    check_dependencies(root)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--oauth-json', type=Path, help='Optional existence check; never reads contents.')
    args = parser.parse_args()
    try:
        preflight(Path.cwd(), args.oauth_json)
    except PreflightError as error:
        print('Preflight blocked:', error, file=sys.stderr)
        return 1
    except (OSError, ValueError):
        print('Preflight blocked: a local path or requirements file could not be checked.', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
