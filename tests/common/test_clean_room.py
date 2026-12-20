from pathlib import Path

from scripts.check_clean_room import BLOCKED_DIGESTS, find_violations_in_text, hash_term, scan_files


def test_should_detect_synthetic_blocked_term_case_insensitively_even_inside_compound_identifiers() -> None:
    # Given
    custom_salt = 'unit-test-salt:'
    forbidden_word = 'acmecorp'
    custom_digests = frozenset({hash_term(forbidden_word, salt=custom_salt)})
    sample_text = 'class AcmeCorpBackendService:\n    pass\n'

    # When
    violations = find_violations_in_text(
        sample_text,
        blocked_digests=custom_digests,
        lengths=(len(forbidden_word),),
        salt=custom_salt,
    )

    # Then
    assert violations == [(1, 'acmecorp')]
    assert len(BLOCKED_DIGESTS) == 7


def test_should_pass_clean_files_and_skip_binary_payloads_when_scanning_paths(tmp_path: Path) -> None:
    # Given
    clean_file = tmp_path / 'service.py'
    clean_file.write_text("print('checkout-service healthy')\n", encoding='utf-8')
    binary_file = tmp_path / 'demo.gif'
    binary_file.write_bytes(b'GIF89a\x00\x01\x02binarydata')

    # When
    errors = scan_files([clean_file, binary_file], repo_root=tmp_path)

    # Then
    assert errors == []
