"""The fetch guard.

/tools/web-fetch takes a URL from the caller and requests it from inside the
network the backend runs in. The API has no authentication and open CORS, so the
caller can be any page open in the operator's browser. Every URL below reaches
something it should not if this guard regresses.
"""
import pytest

from app.services.web import BlockedTarget, assert_fetchable


@pytest.mark.parametrize("url", [
    "http://localhost:7833/collections",          # this project's own vector database
    "http://localhost:7799/collection",           # the API itself
    "http://127.0.0.1/admin",
    "http://[::1]/",
    "http://169.254.169.254/metadata/instance",   # cloud instance metadata
    "http://metadata.google.internal/",
    "http://10.0.0.5/internal",
    "http://192.168.1.1/",
    "http://172.16.4.4/",
    "http://0.0.0.0/",
    "localhost:7799/health",                      # schemeless, still loopback
])
def test_private_and_metadata_targets_are_refused(url):
    with pytest.raises(BlockedTarget):
        assert_fetchable(url)


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://example.com/x",
                                 "gopher://example.com/"])
def test_non_http_schemes_are_refused(url):
    with pytest.raises(BlockedTarget, match="only http and https"):
        assert_fetchable(url)


def test_a_url_with_no_host_is_refused():
    with pytest.raises(BlockedTarget):
        assert_fetchable("http:///nohost")


@pytest.mark.parametrize("url,expected", [
    ("https://example.com/page", "https://example.com/page"),
    ("example.com", "https://example.com"),
    ("http://example.com/a?b=c", "http://example.com/a?b=c"),
])
def test_public_pages_are_allowed_and_normalised(url, expected):
    assert assert_fetchable(url) == expected


def test_an_unresolvable_name_is_not_a_policy_block():
    """A typo should fail later as a fetch error, not here as a refusal."""
    assert assert_fetchable("https://nonexistent.invalid/x") == "https://nonexistent.invalid/x"
