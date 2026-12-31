from backend.security import (
    hash_password,
    hash_session_token,
    new_session_token,
    verify_password,
)


def test_password_hash_verifies_without_storing_plaintext():
    password = "Correct-Horse-Battery-42!"
    encoded = hash_password(password)

    assert encoded != password
    assert verify_password(encoded, password)
    assert not verify_password(encoded, "incorrect-password")


def test_password_requires_minimum_length():
    try:
        hash_password("short")
    except ValueError as error:
        assert "12 characters" in str(error)
    else:
        raise AssertionError("Short passwords must be rejected.")


def test_session_token_is_random_and_only_digest_is_stored():
    first = new_session_token()
    second = new_session_token()

    assert first != second
    assert len(hash_session_token(first)) == 64
    assert hash_session_token(first) != first
    assert hash_session_token(first) != hash_session_token(second)
