import argparse
import hashlib
import re
import subprocess
import sys
from pathlib import Path

CLEAN_ROOM_SALT = 'rootcause-mcp-clean-room-v1:'
BLOCKED_TERM_LENGTHS = (4, 5, 6, 7, 8, 12)
BLOCKED_DIGESTS = frozenset(
    {
        '0be3a904818af695c2854e99ea0f559bb0293838041fe063f7e0a00f0de2f6d7',
        '207a3f1ee5fc06aee74f1a455131b1e56444dc5876cc94ca1dc6dcf244ada9c9',
        '23eefee618a4bd0fe32730bebef79063e126cd3e6bb2a80c77af564062099afe',
        'adad36a96df761ce41997d9de6eedf681555982e9326b37af6eeff3a4e5ef1e8',
        'cb347db6c6668fbe5873f307c1eb0814da4111e0a707e02247dbc1ec9c327505',
        'dcebe188807098b025550e5413a792fbde33887f97b38d95506c0d4461b943b5',
        'de6ce67f7c2f6fb2487248f6731c2a68dee91ada0a482c3dc09970d47710b907',
    },
)
ALPHA_RUN_PATTERN = re.compile(r'[a-z]+')


def hash_term(term: str, salt: str = CLEAN_ROOM_SALT) -> str:
    return hashlib.sha256(f'{salt}{term.lower()}'.encode()).hexdigest()


def find_violations_in_text(
    text: str,
    blocked_digests: frozenset[str] = BLOCKED_DIGESTS,
    lengths: tuple[int, ...] = BLOCKED_TERM_LENGTHS,
    salt: str = CLEAN_ROOM_SALT,
) -> list[tuple[int, str]]:
    violations: list[tuple[int, str]] = []
    for line_number, line in enumerate(text.splitlines(), start=1):
        lowered = line.lower()
        for match in ALPHA_RUN_PATTERN.finditer(lowered):
            token = match.group(0)
            token_len = len(token)
            for window_len in lengths:
                if token_len < window_len:
                    continue
                for idx in range(token_len - window_len + 1):
                    candidate = token[idx : idx + window_len]
                    if hash_term(candidate, salt=salt) in blocked_digests:
                        violations.append((line_number, candidate))
    return violations


def list_tracked_files(repo_root: Path) -> list[Path]:
    result = subprocess.run(
        ['git', 'ls-files', '-z'],
        cwd=repo_root,
        check=True,
        capture_output=True,
    )
    entries = [entry.decode('utf-8') for entry in result.stdout.split(b'\x00') if entry]
    return [repo_root / entry for entry in entries]


def scan_files(paths: list[Path], repo_root: Path | None = None) -> list[str]:
    errors: list[str] = []
    for path in paths:
        if not path.is_file():
            continue
        display_path = str(path.relative_to(repo_root)) if repo_root and path.is_relative_to(repo_root) else str(path)
        for _, matched in find_violations_in_text(display_path):
            errors.append(f'{display_path}:0: forbidden reference term in file path ({matched})')

        raw = path.read_bytes()
        if b'\x00' in raw:
            continue
        text = raw.decode('utf-8', errors='replace')
        for line_number, matched in find_violations_in_text(text):
            errors.append(f'{display_path}:{line_number}: forbidden reference term ({matched})')
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Verify no private reference project names appear in tracked files.')
    parser.add_argument('--all', action='store_true', help='Scan all git-tracked files in the repository.')
    parser.add_argument('files', nargs='*', help='Specific files to scan (passed by pre-commit).')
    args = parser.parse_args(argv)

    repo_root = Path(__file__).resolve().parents[1]
    if args.all or not args.files:
        targets = list_tracked_files(repo_root)
    else:
        targets = [Path(f).resolve() for f in args.files]

    errors = scan_files(targets, repo_root=repo_root)
    if errors:
        for err in errors:
            print(f'[clean-room] {err}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
