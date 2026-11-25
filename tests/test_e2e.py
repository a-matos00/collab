import keyring
import keyring.backends.fail
import pytest

import e2e

KEYS = {1: e2e.new_key(), 2: e2e.new_key()}


def test_value_round_trip_and_associated_data():
    value = e2e.encrypt_text(KEYS, 2, "secret plan", "t|chat|m1|text")
    assert value.startswith("e1.") and "secret" not in value
    assert e2e.decrypt_text(KEYS, value, "t|chat|m1|text") == "secret plan"
    with pytest.raises(e2e.DecryptError):
        e2e.decrypt_text(KEYS, value, "t|chat|m2|text")  # moved to another message
    with pytest.raises(e2e.DecryptError):
        e2e.decrypt_text({1: KEYS[1]}, value, "t|chat|m1|text")  # key version 2 missing
    with pytest.raises(e2e.DecryptError):
        e2e.decrypt_text(KEYS, "plain text", "t|chat|m1|text")


def test_tampered_value_fails():
    value = e2e.encrypt_text(KEYS, 1, "hello", "a")
    raw = bytearray(e2e.b64d(value[3:]))
    raw[-1] ^= 1
    with pytest.raises(e2e.DecryptError):
        e2e.decrypt_text(KEYS, "e1." + e2e.b64e(bytes(raw)), "a")


def test_signatures_and_sealing():
    d = e2e.Device.new()
    sig = d.sign("invite", {"team": "t", "email": "a@b"})
    assert e2e.verify(d.sign_pk, "invite", {"team": "t", "email": "a@b"}, sig)
    assert not e2e.verify(d.sign_pk, "invite", {"team": "t", "email": "c@b"}, sig)
    assert not e2e.verify(d.sign_pk, "rotate", {"team": "t", "email": "a@b"}, sig)
    assert not e2e.verify(e2e.Device.new().sign_pk, "invite", {"team": "t", "email": "a@b"}, sig)
    assert d.unseal(e2e.seal(d.enc_pk, b"key")) == b"key"
    with pytest.raises(e2e.DecryptError):
        e2e.Device.new().unseal(e2e.seal(d.enc_pk, b"key"))
    again = e2e.Device.from_json(d.to_json())
    assert (again.enc_pk, again.sign_pk) == (d.enc_pk, d.sign_pk)


def test_stamp_needs_the_team_key():
    p = e2e.stamp_payload("t", "u", "d", "enc", "sign", 1)
    s = e2e.stamp(KEYS[1], p)
    assert e2e.check_stamp(KEYS[1], p, s)
    assert not e2e.check_stamp(KEYS[2], p, s)
    assert not e2e.check_stamp(KEYS[1], {**p, "user": "other"}, s)


def test_invite_lock():
    secret = e2e.nacl.utils.random(e2e.INVITE_SECRET_BYTES)
    locked = e2e.lock(secret, {"team": "t", "key": "k"})
    assert e2e.unlock(secret, locked) == {"team": "t", "key": "k"}
    with pytest.raises(e2e.DecryptError):
        e2e.unlock(e2e.nacl.utils.random(32), locked)


def test_refuses_a_keychain_that_is_not_the_os_one():
    current = keyring.get_keyring()
    try:
        keyring.set_keyring(keyring.backends.fail.Keyring())
        with pytest.raises(e2e.KeychainUnavailable):
            e2e.require_os_keychain()
    finally:
        keyring.set_keyring(current)
