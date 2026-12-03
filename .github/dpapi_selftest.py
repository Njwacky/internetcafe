"""Windows-only CI check: the real DPAPI paths of ai_key_store AND local_crypto work.

Run by the Windows build job. Fails the build if saving/loading a key with genuine
Windows data protection does not round-trip, if a wrong PIN is accepted, or if the
sealed-at-rest envelopes (settings/sales/recovery) cannot open on Windows.
"""
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import ai_key_store as store  # noqa: E402
import local_crypto  # noqa: E402


def main() -> int:
    if sys.platform != "win32":
        print("Not Windows - skipping DPAPI self-test.")
        return 0
    assert store.os_protection_available()
    raw = b"cafe-desk dpapi self-test \x00\xff"
    wrapped = store._os_protect(raw)
    assert wrapped != raw and store._os_unprotect(wrapped) == raw, "DPAPI round trip failed"
    try:
        store._os_unprotect(b"not a dpapi blob")
    except OSError:
        pass
    else:
        raise AssertionError("DPAPI accepted garbage")

    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / store.FILE_NAME
        key = "gsk_SelfTestKey0123456789abcdefWXYZ"
        store.save_key(key, "48291573", provider="Groq (api.groq.com)", model="openai/gpt-oss-120b", path=path)
        info = store.saved_key_info(path)
        assert info["protection"] == "dpapi+pin", info
        assert key not in path.read_text(encoding="utf-8")
        assert store.load_key("48291573", path=path)["api_key"] == key
        try:
            store.load_key("00000000", path=path)
        except store.SavedKeyError:
            pass
        else:
            raise AssertionError("wrong PIN accepted")
    # local_crypto must also round-trip on Windows: its DPAPI wrap protects
    # settings.json (non-sensitive) and pre-unlock sensitive stores. A broken
    # DATA_BLOB call here crashes or corrupts memory on the first seal.
    with tempfile.TemporaryDirectory() as d:
        base = Path(d)
        payload = b"cafe-desk sealed store \x00\xff self-test"
        for sensitive in (False, True):
            sealed = local_crypto.seal_bytes(payload, base_dir=base, sensitive=sensitive)
            assert local_crypto.is_sealed(sealed), "seal_bytes produced no envelope"
            assert sealed != payload, "sealed file contains plaintext"
            assert local_crypto.open_sealed_bytes(sealed, base_dir=base) == payload, (
                f"local_crypto DPAPI/keyfile round trip failed (sensitive={sensitive})"
            )
        # PIN-mode seal (strong wrap) must round-trip too.
        local_crypto.note_unlocked("48291573")
        sealed = local_crypto.seal_bytes(payload, base_dir=base, sensitive=True)
        assert b"cafe-desk sealed store" not in sealed
        assert local_crypto.open_sealed_bytes(sealed, base_dir=base) == payload, (
            "local_crypto PIN-wrapped round trip failed"
        )
        # Wrong base_dir (e.g. recovery files opened from a subfolder) must not
        # mint a fresh keyfile: parent search has to find the real wrap key.
        sub = base / "recovery"
        sub.mkdir()
        sealed = local_crypto.seal_bytes(payload, base_dir=base, sensitive=False)
        assert local_crypto.open_sealed_bytes(sealed, base_dir=sub) == payload, (
            "keyfile parent search failed"
        )
    print("Windows DPAPI self-test passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
