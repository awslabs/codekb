"""scp-style and bare host:path git remotes are rewritten to https, then fully validated."""

import ipaddress

import pytest

from src.authz.repo_key import repo_key
from src.service.codekb_service import ServiceError, validate_git_url
from src.service.git_url_forms import normalize_git_url

_PUBLIC_IP = ipaddress.ip_address("93.184.216.34")


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("CODEKB_ALLOWED_GIT_HOSTS", "github.com example.com")
    monkeypatch.setattr(
        "src.service.codekb_service._resolve_host_addresses", lambda hostname: [_PUBLIC_IP]
    )


# Inputs that look like host:path but must never be rewritten.
_NOT_REWRITTEN = [
    "localhost:x",
    "C:\\x",
    "C:/x",
    "ext::sh -c id",
    "github.com:22/p",
    "github.com:22",
    "github.com:/o/r",
    "github.com://x",
    "github.com:o//r",
    "github.com:o/../r",
    "github.com:..",
    "file:///x",
    "https://github.com/o/r.git",
    "ssh://git@github.com/o/r.git",
    "-github.com:o/r",
    "--upload-pack=x.y:o/r",
    "git@-github.com:o/r",
    "git@github.com:-o/r",
    "git@github.com:o/r\n",
    "git@github.com:o/r ",
    " git@github.com:o/r",
    "git@github.com:o/r\tx",
    "git@git hub.com:o/r",
    "git@github.com?@evil.example.net:o/r",
    "git@github.com#@evil.example.net:o/r",
    "git@github.com@evil.example.net:o/r",
    "github.com%2Fevil:o/r",
    "github.com%40evil.example.net:o/r",
    "git@github.com:o/r%20x",
    "git@github.com:o/r?x=1",
    "git@github.com:o/r#x",
    "git@github.com:o\\r",
    "git@github.com:o:r",
    "git:x@github.com:o/r",
    "git@github.com\r:o/r",
    "git@github.com\n:o/r",
    "git@github.com:o/r\r\nx",
    "git@github.com".replace("h", "\u04bb") + ":o/r",  # Cyrillic-lookalike letter in the host
    "git@github.com:o/\u0440",  # non-ASCII path
    "\uff47it@github.com:o/r",  # fullwidth user
    "git@github\u3002com:o/r",  # ideographic full stop
    "git@github.com.:o/r",
    "git@.github.com:o/r",
    "git@github..com:o/r",
    "git@[::1]:o/r",
    "git@localhost:o/r",
    "",
]


class TestNormalize:
    def test_scp_with_user_becomes_https(self):
        assert normalize_git_url("git@github.com:org/repo.git") == "https://github.com/org/repo.git"

    def test_bare_host_path_becomes_https(self):
        assert normalize_git_url("github.com:org/repo.git") == "https://github.com/org/repo.git"

    def test_nested_group_path_is_kept(self):
        assert (
            normalize_git_url("git@gitlab.example.com:g/sub/repo")
            == "https://gitlab.example.com/g/sub/repo"
        )

    def test_user_name_is_dropped(self):
        out = normalize_git_url("someone@github.com:o/r.git")
        assert out == "https://github.com/o/r.git"
        assert "someone" not in out

    def test_https_and_ssh_urls_are_unchanged(self):
        for url in ("https://github.com/o/r.git", "ssh://git@github.com/o/r.git"):
            assert normalize_git_url(url) == url

    @pytest.mark.parametrize("value", _NOT_REWRITTEN)
    def test_non_hosts_are_not_rewritten(self, value):
        assert normalize_git_url(value) == value

    def test_leading_dash_is_never_rewritten(self):
        for value in ("-o/x:y.z", "--upload-pack=touch x:a/b", "-x.com:a/b", "git@-x.com:a/b"):
            assert normalize_git_url(value) == value

    @pytest.mark.parametrize(
        "value",
        ["git@github.com:org/repo.git", "github.com:org/repo.git", "https://x.io/a", "junk"],
    )
    def test_normalise_is_idempotent(self, value):
        once = normalize_git_url(value)
        assert normalize_git_url(once) == once

    def test_never_raises_on_non_matching_input(self):
        for value in ("\x00", "a:b" * 1000, ":" * 50, "@" * 50, "\ud800"):
            assert normalize_git_url(value) == value

    @pytest.mark.parametrize(
        "value",
        [
            "git@github.com:o/r",
            "github.com:o/r.git",
            "a-b.example.co.uk:x/y/z.git",
            "u@a.b:c",
            "u.v-w@Host.Example.com:~user/r+x.git",
        ],
    )
    def test_rewrite_only_emits_plain_ascii_host_authority(self, value):
        out = normalize_git_url(value)
        assert out != value
        assert out.isascii()
        rest = out[len("https://") :]
        authority, _, path = rest.partition("/")
        from urllib.parse import urlparse

        parts = urlparse(out)
        assert parts.netloc == authority
        assert parts.hostname == authority.lower()
        assert parts.username is None and parts.password is None
        assert parts.query == "" and parts.fragment == ""
        assert not any(ch in path for ch in "?#%\\@: \t\r\n")
        # the path is exactly the text after the first colon of the input
        assert path == value.split(":", 1)[1]


class TestValidate:
    def test_validate_accepts_scp_form_on_allowlisted_host(self):
        assert validate_git_url("git@github.com:o/r.git") == "https://github.com/o/r.git"
        assert validate_git_url("github.com:o/r.git") == "https://github.com/o/r.git"

    def test_validate_rejects_scp_form_on_unlisted_host(self):
        for url in ("git@evil.example.net:o/r.git", "evil.example.net:o/r.git"):
            with pytest.raises(ServiceError, match="not in the allowed Git hosts"):
                validate_git_url(url)

    def test_validate_rejects_scp_form_with_no_allowlist(self, monkeypatch):
        monkeypatch.delenv("CODEKB_ALLOWED_GIT_HOSTS", raising=False)
        with pytest.raises(ServiceError, match="No Git hosts are permitted"):
            validate_git_url("git@github.com:o/r.git")

    def test_validate_rejects_scp_form_resolving_to_private_address(self, monkeypatch):
        monkeypatch.delenv("CODEKB_ALLOW_PRIVATE_GIT_ADDRESSES", raising=False)
        monkeypatch.setattr(
            "src.service.codekb_service._resolve_host_addresses",
            lambda hostname: [ipaddress.ip_address("169.254.169.254")],
        )
        with pytest.raises(ServiceError):
            validate_git_url("git@github.com:o/r.git")

    def test_validate_returns_the_rewritten_url_not_the_input(self):
        out = validate_git_url("  git@github.com:o/r.git  ")
        assert out == "https://github.com/o/r.git"
        assert "@" not in out

    def test_normalised_url_is_what_validate_returns(self):
        raw = "github.com:org/repo.git"
        assert validate_git_url(raw) == normalize_git_url(raw)

    def test_validate_is_idempotent_on_its_output(self):
        once = validate_git_url("git@github.com:o/r.git")
        assert validate_git_url(once) == once

    def test_repo_key_matches_after_normalising(self):
        key = repo_key("git@github.com:org/repo.git")
        assert key == "github.com/org/repo"
        assert repo_key(validate_git_url("github.com:org/repo.git")) == key
        assert repo_key(validate_git_url("git@github.com:org/repo.git")) == key

    @pytest.mark.parametrize(
        "value",
        [
            "git@github.com?@evil.example.net:o/r",
            "github.com%2Fevil:o/r",
            "git@github.com#@evil.example.net:o/r",
            "git@github.com@evil.example.net:o/r",
            "github.com%40evil.example.net:o/r",
            "git@github.com\t@evil.example.net:o/r",
            "git@github.com\r\n@evil.example.net:o/r",
            "git@git\u0131hub.com:o/r",
            "git@github.com\uff0f.evil.example.net:o/r",
            "git@github.com:o/r%2f..%2f",
            "git@github.com:o/r?x@evil.example.net",
        ],
    )
    def test_validate_rejects_authority_tricks_in_scp_form(self, value):
        with pytest.raises(ServiceError, match="invalid host|percent-encoded|must start with"):
            validate_git_url(value)

    @pytest.mark.parametrize(
        "value",
        [
            "--upload-pack=touch /tmp/pwned",
            "-oProxyCommand=x.y:o/r",
            "-github.com:o/r",
            "ext::sh -c id",
            "C:\\x",
            "localhost:x",
            "github.com:22/p",
            "file:///etc/passwd",
        ],
    )
    def test_validate_still_rejects_non_hosts(self, value):
        with pytest.raises(ServiceError):
            validate_git_url(value)

    def test_rewritten_authority_passes_the_urlparse_git_agreement_check(self):
        """The authority urlparse reports equals the text git would read up to the first slash."""
        from urllib.parse import urlparse

        out = validate_git_url("someone@github.com:o/r.git")
        _, _, after = out.partition("://")
        assert after.split("/", 1)[0] == urlparse(out).netloc == "github.com"
