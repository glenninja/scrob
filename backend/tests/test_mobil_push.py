"""Tester för pushnotiserna (routers/mobil_push.py). Krypteringen avkodas här enligt RFC 8291."""
import base64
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

from routers import mobil_push as p


def avkoda(kropp: bytes, ua_privat: ec.EllipticCurvePrivateKey, auth: bytes) -> bytes:
    salt, idlen = kropp[:16], kropp[20]
    as_pub, chiffer = kropp[21:21 + idlen], kropp[21 + idlen:]
    ua_pub = ua_privat.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    delad = ua_privat.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_pub))
    prk = HKDF(hashes.SHA256(), 32, auth, b"WebPush: info\x00" + ua_pub + as_pub).derive(delad)
    cek = HKDF(hashes.SHA256(), 16, salt, b"Content-Encoding: aes128gcm\x00").derive(prk)
    nonce = HKDF(hashes.SHA256(), 12, salt, b"Content-Encoding: nonce\x00").derive(prk)
    ut = AESGCM(cek).decrypt(nonce, chiffer, None)
    assert ut.endswith(b"\x02")
    return ut[:-1]


class KrypteringTests(unittest.TestCase):
    def test_enheten_kan_avkoda(self):
        ua = ec.generate_private_key(ec.SECP256R1())
        auth = b"0123456789abcdef"
        pub = ua.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        kropp = p.kryptera("Åäö – klar".encode(), p._b64(pub), p._b64(auth))
        self.assertEqual(avkoda(kropp, ua, auth), "Åäö – klar".encode())

    def test_rfc8291_bilaga_a(self):
        """Testvärdena i RFC 8291, bilaga A."""
        d = lambda s: p._unb64(s)  # noqa: E731
        ua_pub = "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4"
        auth = "BTBZMqHH6r4Tts7J_aSIgg"
        tillf = ec.derive_private_key(int.from_bytes(d("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"), "big"), ec.SECP256R1())
        salt = d("DGv6ra1nlYgDCS1FRnbzlw")
        kropp = p.kryptera(b"When I grow up, I want to be a watermelon", ua_pub, auth, salt=salt, tillfallig=tillf)
        self.assertEqual(
            p._b64(kropp),
            "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN",
        )


class VapidTests(unittest.TestCase):
    def test_jwt_kan_verifieras_med_publik_nyckel(self):
        v = p.ny_vapid()
        rubrik = p.vapid_rubrik("https://web.push.apple.com/abc", v, nu=1_000_000)
        self.assertTrue(rubrik.startswith("vapid t="))
        jwt, k = rubrik[len("vapid t="):].split(", k=")
        self.assertEqual(k, v["publik"])
        h, c, sig = jwt.split(".")
        krav = json.loads(p._unb64(c))
        self.assertEqual(krav["aud"], "https://web.push.apple.com")
        self.assertEqual(krav["exp"], 1_000_000 + 12 * 3600)
        s = p._unb64(sig)
        pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), p._unb64(v["publik"]))
        pub.verify(encode_dss_signature(int.from_bytes(s[:32], "big"), int.from_bytes(s[32:], "big")),
                   f"{h}.{c}".encode(), ec.ECDSA(hashes.SHA256()))

    def test_nycklar_skapas_en_gang(self):
        mobil: dict = {}
        v1, ny1 = p.vapid_for(mobil)
        v2, ny2 = p.vapid_for(mobil)
        self.assertTrue(ny1)
        self.assertFalse(ny2)
        self.assertEqual(v1, v2)
        self.assertGreaterEqual(len(mobil["push"]["hemlig"]), 16)


class HookTests(unittest.TestCase):
    def test_film_importerad(self):
        h = p.tolka_hook("film", {"eventType": "Download", "movie": {"title": "Dune", "tmdbId": 438631}})
        self.assertEqual(p.notistext(h), {"titel": "Dune", "text": "Filmen är nedladdad och redo att se.", "url": "/m/titel/film/438631"})

    def test_ett_och_flera_avsnitt(self):
        kropp = {"eventType": "Download", "series": {"title": "Andor", "tmdbId": 83867, "tvdbId": 393189},
                 "episodes": [{"seasonNumber": 2, "episodeNumber": 3}]}
        self.assertEqual(p.notistext(p.tolka_hook("serie", kropp))["text"], "S02E03 är nedladdat.")
        kropp["episodes"].append({"seasonNumber": 2, "episodeNumber": 4})
        self.assertEqual(p.notistext(p.tolka_hook("serie", kropp))["text"], "2 nya avsnitt är nedladdade.")

    def test_test_uppgradering_och_andra_handelser_ger_ingen_notis(self):
        film = {"movie": {"title": "X", "tmdbId": 1}}
        self.assertIsNone(p.tolka_hook("film", {"eventType": "Test", **film}))
        self.assertIsNone(p.tolka_hook("film", {"eventType": "Grab", **film}))
        self.assertIsNone(p.tolka_hook("film", {"eventType": "Download", "isUpgrade": True, **film}))

    def test_begart_matchas_pa_tmdb_eller_tvdb(self):
        mobil: dict = {}
        p.lagg_till_begart(mobil, "serie", 83867, 393189)
        self.assertIsNotNone(p.hittad_i_begart(mobil, "serie", 83867, None))
        self.assertEqual(p.hittad_i_begart(mobil, "serie", None, 393189)["tmdb"], 83867)
        self.assertIsNone(p.hittad_i_begart(mobil, "film", 83867, None))

    def test_begart_har_tak_och_dubbletter_slas_ihop(self):
        mobil: dict = {}
        for i in range(p.MAX_BEGART + 20):
            p.lagg_till_begart(mobil, "film", i)
        p.lagg_till_begart(mobil, "film", p.MAX_BEGART + 19)
        self.assertEqual(len(mobil["begart"]), p.MAX_BEGART)


if __name__ == "__main__":
    unittest.main()
