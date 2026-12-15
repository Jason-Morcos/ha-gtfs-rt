import importlib.util
import unittest
from pathlib import Path

NET_PATH = Path(__file__).resolve().parents[1] / "custom_components" / "gtfs_rt" / "net.py"
SPEC = importlib.util.spec_from_file_location("gtfs_rt_net_under_test", NET_PATH)
NET = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
SPEC.loader.exec_module(NET)


class FakeResponse:
    def __init__(self, status_code=200, location=None):
        self.status_code = status_code
        self.headers = {"Location": location} if location else {}
        self.closed = False

    def close(self):
        self.closed = True


class RecordingGet:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.responses.pop(0)


CREDENTIAL_HEADERS = {
    "Authorization": "Bearer secret",
    "apikey": "secret",
    "x-api-key": "secret",
    "X-Custom-Token": "secret",
    "Accept": "application/x-protobuf",
    "User-Agent": "gtfs-rt",
}


class SafeRedirectTests(unittest.TestCase):
    def test_cross_host_redirect_drops_every_credential_header(self):
        first = FakeResponse(302, "https://cdn.example.net/feed.pb")
        get = RecordingGet([first, FakeResponse(200)])

        response = NET.get_with_safe_redirects(
            get, "https://api.example.com/feed.pb", headers=CREDENTIAL_HEADERS, timeout=5
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(first.closed)
        self.assertEqual(get.calls[0][1]["headers"], CREDENTIAL_HEADERS)
        self.assertEqual(
            get.calls[1][1]["headers"],
            {"Accept": "application/x-protobuf", "User-Agent": "gtfs-rt"},
        )
        self.assertEqual(get.calls[1][0], "https://cdn.example.net/feed.pb")
        for _url, kwargs in get.calls:
            self.assertFalse(kwargs["allow_redirects"])
            self.assertEqual(kwargs["timeout"], 5)

    def test_cross_port_redirect_drops_credentials(self):
        get = RecordingGet([FakeResponse(307, "https://api.example.com:8443/x"), FakeResponse()])
        NET.get_with_safe_redirects(get, "https://api.example.com/feed", headers={"apikey": "k"})
        self.assertEqual(get.calls[1][1]["headers"], {})

    def test_same_origin_and_https_upgrade_keep_credentials(self):
        get = RecordingGet(
            [
                FakeResponse(301, "https://api.example.com/feed"),
                FakeResponse(302, "/v2/feed"),
                FakeResponse(),
            ]
        )
        NET.get_with_safe_redirects(get, "http://api.example.com/feed", headers={"apikey": "k"})
        self.assertEqual([call[0] for call in get.calls][1:], [
            "https://api.example.com/feed",
            "https://api.example.com/v2/feed",
        ])
        for _url, kwargs in get.calls:
            self.assertEqual(kwargs["headers"], {"apikey": "k"})

    def test_https_downgrade_drops_credentials(self):
        get = RecordingGet([FakeResponse(302, "http://api.example.com/feed"), FakeResponse()])
        NET.get_with_safe_redirects(get, "https://api.example.com/feed", headers={"apikey": "k"})
        self.assertEqual(get.calls[1][1]["headers"], {})

    def test_query_params_are_not_reapplied_after_redirect(self):
        get = RecordingGet([FakeResponse(302, "https://api.example.com/next?page=2"), FakeResponse()])
        NET.get_with_safe_redirects(
            get, "https://api.example.com/feed", params={"stop": "1"}, headers={}
        )
        self.assertEqual(get.calls[0][1]["params"], {"stop": "1"})
        self.assertNotIn("params", get.calls[1][1])

    def test_too_many_redirects_raises(self):
        get = RecordingGet([FakeResponse(302, "/loop") for _ in range(NET.MAX_REDIRECTS + 1)])
        with self.assertRaises(NET.RedirectError):
            NET.get_with_safe_redirects(get, "https://api.example.com/feed")
        self.assertEqual(len(get.calls), NET.MAX_REDIRECTS + 1)

    def test_non_http_redirect_scheme_is_rejected(self):
        get = RecordingGet([FakeResponse(302, "file:///etc/passwd")])
        with self.assertRaises(NET.RedirectError):
            NET.get_with_safe_redirects(get, "https://api.example.com/feed")

    def test_redirect_without_location_is_returned(self):
        get = RecordingGet([FakeResponse(302)])
        response = NET.get_with_safe_redirects(get, "https://api.example.com/feed")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(get.calls), 1)


    def test_backslash_host_confusion_drops_credentials(self):
        for location in (
            "https://evil.example\\@api.example.com/x",
            "//evil.example\\@api.example.com/x",
        ):
            with self.subTest(location=location):
                get = RecordingGet([FakeResponse(302, location), FakeResponse()])
                NET.get_with_safe_redirects(
                    get, "https://api.example.com/feed", headers={"apikey": "k"}
                )
                self.assertEqual(get.calls[1][1]["headers"], {})

    def test_same_origin_cookies_are_replayed_and_dropped_cross_origin(self):
        first = FakeResponse(302, "/step")
        first.cookies = {"route": "a"}
        second = FakeResponse(302, "https://cdn.example.net/feed")
        second.cookies = {"other": "b"}
        get = RecordingGet([first, second, FakeResponse()])

        NET.get_with_safe_redirects(get, "https://api.example.com/feed", headers={})

        self.assertNotIn("cookies", get.calls[0][1])
        self.assertEqual(get.calls[1][1]["cookies"], {"route": "a"})
        self.assertNotIn("cookies", get.calls[2][1])

    def test_utf8_location_is_decoded_like_requests(self):
        location = "/m\u00e9tro".encode("utf8").decode("latin1")
        get = RecordingGet([FakeResponse(302, location), FakeResponse()])
        NET.get_with_safe_redirects(get, "https://api.example.com/feed")
        self.assertEqual(get.calls[1][0], "https://api.example.com/m\u00e9tro")

if __name__ == "__main__":
    unittest.main()
