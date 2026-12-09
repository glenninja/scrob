"""Tests for the push notifications (routers/mobile_push.py). The encryption is decoded here according to RFC 8291."""
import json
import os
import unittest

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost/test")

from routers import mobile_push as p


def decrypt(body: bytes, ua_private: ec.EllipticCurvePrivateKey, auth: bytes) -> bytes:
    salt, idlen = body[:16], body[20]
    as_pub, ciphertext = body[21:21 + idlen], body[21 + idlen:]
    ua_pub = ua_private.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    shared = ua_private.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_pub))
    prk = HKDF(hashes.SHA256(), 32, auth, b"WebPush: info\x00" + ua_pub + as_pub).derive(shared)
    cek = HKDF(hashes.SHA256(), 16, salt, b"Content-Encoding: aes128gcm\x00").derive(prk)
    nonce = HKDF(hashes.SHA256(), 12, salt, b"Content-Encoding: nonce\x00").derive(prk)
    out = AESGCM(cek).decrypt(nonce, ciphertext, None)
    assert out.endswith(b"\x02")
    return out[:-1]


class EncryptionTests(unittest.TestCase):
    def test_device_can_decrypt(self):
        ua = ec.generate_private_key(ec.SECP256R1())
        auth = b"0123456789abcdef"
        pub = ua.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        body = p.encrypt("Åäö – klar".encode(), p._b64(pub), p._b64(auth))
        self.assertEqual(decrypt(body, ua, auth), "Åäö – klar".encode())

    def test_rfc8291_appendix_a(self):
        """The test vectors in RFC 8291, appendix A."""
        d = lambda s: p._unb64(s)  # noqa: E731
        ua_pub = "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4"
        auth = "BTBZMqHH6r4Tts7J_aSIgg"
        eph = ec.derive_private_key(int.from_bytes(d("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"), "big"), ec.SECP256R1())
        salt = d("DGv6ra1nlYgDCS1FRnbzlw")
        body = p.encrypt(b"When I grow up, I want to be a watermelon", ua_pub, auth, salt=salt, ephemeral=eph)
        self.assertEqual(
            p._b64(body),
            "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN",
        )


class VapidTests(unittest.TestCase):
    def test_jwt_can_be_verified_with_public_key(self):
        v = p.new_vapid()
        header = p.vapid_header("https://web.push.apple.com/abc", v, now=1_000_000)
        self.assertTrue(header.startswith("vapid t="))
        jwt, k = header[len("vapid t="):].split(", k=")
        self.assertEqual(k, v["public"])
        h, c, sig = jwt.split(".")
        claims = json.loads(p._unb64(c))
        self.assertEqual(claims["aud"], "https://web.push.apple.com")
        self.assertEqual(claims["exp"], 1_000_000 + 12 * 3600)
        s = p._unb64(sig)
        pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), p._unb64(v["public"]))
        pub.verify(encode_dss_signature(int.from_bytes(s[:32], "big"), int.from_bytes(s[32:], "big")),
                   f"{h}.{c}".encode(), ec.ECDSA(hashes.SHA256()))

    def test_keys_are_created_once(self):
        mobile: dict = {}
        v1, new1 = p.vapid_for(mobile)
        v2, new2 = p.vapid_for(mobile)
        self.assertTrue(new1)
        self.assertFalse(new2)
        self.assertEqual(v1, v2)
        self.assertGreaterEqual(len(mobile["push"]["secret"]), 16)


class HookTests(unittest.TestCase):
    def test_movie_imported(self):
        h = p.parse_hook("movie", {"eventType": "Download", "movie": {"title": "Dune", "tmdbId": 438631}})
        self.assertEqual(p.notification_text(h), {"title": "Dune", "body": "Filmen är nedladdad och redo att se.", "url": "/m/title/movie/438631"})

    def test_one_and_several_episodes(self):
        body = {"eventType": "Download", "series": {"title": "Andor", "tmdbId": 83867, "tvdbId": 393189},
                "episodes": [{"seasonNumber": 2, "episodeNumber": 3}]}
        self.assertEqual(p.notification_text(p.parse_hook("series", body))["body"], "S02E03 är nedladdat.")
        body["episodes"].append({"seasonNumber": 2, "episodeNumber": 4})
        self.assertEqual(p.notification_text(p.parse_hook("series", body))["body"], "2 nya avsnitt är nedladdade.")
        self.assertEqual(p.notification_text(p.parse_hook("series", body))["url"], "/m/title/series/83867")

    def test_test_upgrade_and_other_events_give_no_notification(self):
        movie = {"movie": {"title": "X", "tmdbId": 1}}
        self.assertIsNone(p.parse_hook("movie", {"eventType": "Test", **movie}))
        self.assertIsNone(p.parse_hook("movie", {"eventType": "Grab", **movie}))
        self.assertIsNone(p.parse_hook("movie", {"eventType": "Download", "isUpgrade": True, **movie}))

    def test_requested_matched_on_tmdb_or_tvdb(self):
        mobile: dict = {}
        p.add_requested(mobile, "series", 83867, 393189)
        self.assertIsNotNone(p.find_requested(mobile, "series", 83867, None))
        self.assertEqual(p.find_requested(mobile, "series", None, 393189)["tmdb"], 83867)
        self.assertIsNone(p.find_requested(mobile, "movie", 83867, None))

    def test_requested_is_capped_and_duplicates_merged(self):
        mobile: dict = {}
        for i in range(p.MAX_REQUESTED + 20):
            p.add_requested(mobile, "movie", i)
        p.add_requested(mobile, "movie", p.MAX_REQUESTED + 19)
        self.assertEqual(len(mobile["requested"]), p.MAX_REQUESTED)

    def test_requested_found_in_moved_settings(self):
        """A title requested before the move is still found after it (the webhook reads the moved view)."""
        from routers.mobile_home import migrate_mobile_preferences
        moved = migrate_mobile_preferences({"begart": [{"typ": "serie", "tmdb": 83867, "tvdb": 393189}]})
        self.assertIsNotNone(p.find_requested(moved, "series", None, 393189))


class WebhookRouteTests(unittest.TestCase):
    def test_new_and_old_path_use_the_same_function(self):
        routes = {r.path: r.endpoint for r in p.hook_router.routes}
        self.assertIs(routes["/mobile-push/{secret}"], p.hook)
        self.assertIs(routes["/mobil-push/{secret}"], p.hook)


if __name__ == "__main__":
    unittest.main()
