"""AWS CodeCommit repositories: signed with the server's role, readable by the creator."""

import base64
import datetime
import hashlib
import hmac
import ipaddress
import json
import subprocess
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from botocore.credentials import ReadOnlyCredentials

from src.api.gates import gate_repo_read
from src.authz import repo_access
from src.authz.errors import ReadDenied, WriteDenied
from src.gitcreds import codecommit
from src.service.codekb_service import CodeKBService, build_git_env, lookup_repo_visibility
from src.service.errors import ServiceError

HOST = "git-codecommit.us-east-1.amazonaws.com"
URL = f"https://{HOST}/v1/repos/billing"
ARN = "arn:aws:codecommit:us-east-1:111111111111:billing"
NOW = datetime.datetime(2026, 1, 2, 3, 4, 5, tzinfo=datetime.timezone.utc)
CREDENTIALS = ReadOnlyCredentials("AKIDEXAMPLE", "wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY", None)


def _signed_by(credentials=CREDENTIALS):
    return patch.object(codecommit, "_server_credentials", return_value=credentials)


def _listed(arns=ARN):
    values = {"gitcreds.codecommit_repo_arns": arns}
    return patch.object(codecommit, "get_config", side_effect=lambda k, d=None: values.get(k, d))


@pytest.fixture(autouse=True)
def _billing_is_listed():
    with _listed():
        yield


def _user_and_password(header: str) -> tuple[str, str]:
    scheme, token = header.removeprefix("Authorization: ").split(" ")
    assert scheme == "Basic"
    user, password = base64.b64decode(token).decode().split(":", 1)
    return user, password


def _expected_signature(secret: str) -> str:
    """SigV4 for CodeCommit Git, computed from the specification."""
    stamp = "20260102T030405"
    canonical = f"GIT\n/v1/repos/billing\n\nhost:{HOST}\n\nhost\n"
    scope = "20260102/us-east-1/codecommit/aws4_request"
    to_sign = "\n".join(
        ["AWS4-HMAC-SHA256", stamp, scope, hashlib.sha256(canonical.encode()).hexdigest()]
    )
    key = f"AWS4{secret}".encode()
    for part in ("20260102", "us-east-1", "codecommit", "aws4_request"):
        key = hmac.new(key, part.encode(), hashlib.sha256).digest()
    return hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()


# ── which URLs are CodeCommit, and which repositories are enabled ─────────


@pytest.mark.parametrize(
    "url, region",
    [
        (URL, "us-east-1"),
        ("https://git-codecommit-fips.us-west-2.amazonaws.com/v1/repos/r", "us-west-2"),
        ("https://git-codecommit.cn-north-1.amazonaws.com.cn/v1/repos/r", "cn-north-1"),
        (f"https://{HOST.upper()}/v1/repos/r", "us-east-1"),
    ],
)
def test_region_of_codecommit_url(url, region):
    assert codecommit.region_of(url) == region


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/octo/repo.git",
        f"https://{HOST}.example.com/v1/repos/r",
        "https://git-codecommit.example.com/v1/repos/r",
        f"http://{HOST}/v1/repos/r",
        f"ssh://{HOST}/v1/repos/r",
        f"https://{HOST}:8443/v1/repos/r",
        f"https://{HOST}:notaport/v1/repos/r",
        "",
    ],
)
def test_other_urls_are_not_codecommit(url):
    assert codecommit.region_of(url) is None


@pytest.mark.parametrize(
    "arns, url, listed",
    [
        (ARN, URL, True),
        (ARN, URL + "/", True),
        ("arn:aws:codecommit:us-east-1:111111111111:bill*", URL, True),
        (f"arn:aws:codecommit:us-east-1:111111111111:other, {ARN}", URL, True),
        ("", URL, False),
        (ARN, f"https://{HOST}/v1/repos/payroll", False),
        (ARN, "https://git-codecommit.eu-west-1.amazonaws.com/v1/repos/billing", False),
        (ARN, f"https://{HOST}/v1/repos/billing/../payroll", False),
        # The China partition has its own domain.
        (ARN, f"https://{HOST}.cn/v1/repos/billing", False),
        (
            "arn:aws-cn:codecommit:cn-north-1:111111111111:billing",
            "https://git-codecommit.cn-north-1.amazonaws.com.cn/v1/repos/billing",
            True,
        ),
        (
            "arn:aws:codecommit:cn-north-1:111111111111:billing",
            "https://git-codecommit.cn-north-1.amazonaws.com.cn/v1/repos/billing",
            False,
        ),
        # CodeCommit would not see what was signed.
        (ARN, f"https://{HOST.upper()}/v1/repos/billing", False),
        (ARN, URL + "?x=1", False),
        (ARN, URL + "?", False),
        (ARN, URL + "#main", False),
        ("*", URL, False),
        ("billing", URL, False),
    ],
)
def test_only_listed_repositories_are_enabled(arns, url, listed):
    with _listed(arns):
        assert codecommit.is_listed(url) is listed


# ── signing ──────────────────────────────────────────────────────────────


def test_header_matches_the_sigv4_specification():
    with _signed_by():
        user, password = _user_and_password(codecommit.authorization_header(URL, now=NOW))
    assert user == "AKIDEXAMPLE"
    assert password == "20260102T030405Z" + _expected_signature(CREDENTIALS.secret_key)


def test_a_trailing_slash_is_signed_as_the_repository_path():
    with _signed_by():
        _, password = _user_and_password(codecommit.authorization_header(URL + "/", now=NOW))
    assert password == "20260102T030405Z" + _expected_signature(CREDENTIALS.secret_key)


def test_a_session_token_goes_into_the_user_name():
    temporary = ReadOnlyCredentials("ASIAEXAMPLE", "secret", "token/with+chars=")
    with _signed_by(temporary):
        user, _ = _user_and_password(codecommit.authorization_header(URL, now=NOW))
    assert user == "ASIAEXAMPLE%token/with+chars="


def test_nothing_is_signed_for_unlisted_repositories_or_without_credentials():
    with _signed_by(None):
        assert codecommit.authorization_header(URL) is None
    with _signed_by():
        assert codecommit.authorization_header(f"https://user:pw@{HOST}/v1/repos/billing") is None
        assert codecommit.authorization_header(f"https://{HOST}/v1/repos/payroll") is None
        assert codecommit.authorization_header("https://github.com/octo/repo.git") is None


def test_git_gets_the_header_for_this_repository_only():
    with _signed_by():
        env = build_git_env(URL, actor_sub=None)

    def header_for(url):  # what Git would send for a request to url; no network
        argv = ["git", "config", "--get-urlmatch", "http.extraheader", url]
        return subprocess.run(argv, env=env, capture_output=True, text=True).stdout.strip()

    assert header_for(URL + "/info/refs").startswith("Authorization: Basic ")
    assert header_for(f"https://{HOST}/v1/repos/payroll/info/refs") == ""
    assert not any("insteadOf" in v for v in env.values() if isinstance(v, str))
    assert env["GIT_CONFIG_KEY_2"] == "credential.helper" and env["GIT_CONFIG_VALUE_2"] == ""
    assert env["GIT_CONFIG_VALUE_0"] == "false"  # redirects stay off


def _git_would_authenticate_as(url, env, tmp_path) -> str:
    """What Git's credential helpers answer for ``url`` on a host that has them."""
    helper = '"!f() { echo username=HOSTIDENTITY; echo password=HOSTPASSWORD; }; f"'
    config = tmp_path / "gitconfig"
    config.write_text(
        f"[credential]\n\thelper = {helper}\n[credential \"https://{HOST}\"]\n\thelper = {helper}\n"
    )
    env = {**env, "GIT_CONFIG_GLOBAL": str(config), "GIT_CONFIG_NOSYSTEM": "1"}
    done = subprocess.run(
        ["git", "credential", "fill"], input=f"url={url}\n\n", env=env, capture_output=True, text=True
    )
    return done.stdout


@pytest.mark.parametrize(
    "url, credentials",
    [
        (URL, CREDENTIALS),
        (URL, None),
        (f"https://{HOST}/v1/repos/payroll", CREDENTIALS),
    ],
    ids=["signed", "no server credentials", "unlisted"],
)
def test_no_host_credential_helper_answers_for_codecommit(tmp_path, url, credentials):
    with _signed_by(credentials):
        env = build_git_env(url, actor_sub=None)

    assert "HOSTIDENTITY" not in _git_would_authenticate_as(url, env, tmp_path)


def test_other_hosts_keep_their_credential_helpers(tmp_path):
    # Control for the test above: the configured helper does answer.
    url = "https://github.com/octo/repo.git"
    env = build_git_env(url, actor_sub=None)

    config_answer = _git_would_authenticate_as(url, env, tmp_path)
    assert "username=HOSTIDENTITY" in config_answer


# ── branch listing and refresh ───────────────────────────────────────────

UNLISTED = f"https://{HOST}/v1/repos/payroll"


@pytest.fixture
def svc(monkeypatch):
    monkeypatch.setenv("CODEKB_ALLOWED_GIT_HOSTS", HOST)
    monkeypatch.setattr(
        "src.service.codekb_service._resolve_host_addresses",
        lambda hostname: [ipaddress.ip_address("93.184.216.34")],
    )
    return CodeKBService.instance()


def test_branches_of_an_unlisted_repository_are_not_listed(svc, monkeypatch):
    monkeypatch.setattr(
        svc, "_fetch_remote_refs", MagicMock(side_effect=AssertionError("git must not run"))
    )

    with pytest.raises(ServiceError) as err:
        svc.list_remote_branches(UNLISTED, actor_sub="sub-1")

    assert err.value.status_code == 400
    assert "not enabled" in str(err.value)


@pytest.mark.parametrize(
    "url",
    [
        # SSH would use the host's own key, listed or not.
        f"ssh://{HOST}/v1/repos/payroll",
        f"ssh://APKAEXAMPLE@{HOST}/v1/repos/billing",
        f"https://{HOST}:8443/v1/repos/payroll",
    ],
)
def test_codecommit_is_reached_over_https_or_not_at_all(svc, monkeypatch, url):
    monkeypatch.setattr(
        svc, "_fetch_remote_refs", MagicMock(side_effect=AssertionError("git must not run"))
    )

    with pytest.raises(ServiceError) as err:
        svc.list_remote_branches(url, actor_sub="sub-1")

    assert err.value.status_code == 400
    assert "not enabled" in str(err.value)


def test_a_space_cannot_be_refreshed_once_its_repository_is_unlisted(svc):
    doc = {"space_id": "billing-1234", "status": "READY", "git_url": URL, "visibility": "private"}
    svc.kb_manager.s3_client.put_object(
        Bucket=svc.kb_manager._get_s3_bucket(),
        Key="spaces/billing-1234/status.json",
        Body=json.dumps(doc).encode("utf-8"),
    )

    with _listed(""), pytest.raises(ServiceError) as err:
        svc.refresh_space("billing-1234", actor_sub="sub-1")

    assert err.value.status_code == 400
    assert "not enabled" in str(err.value)
    assert svc.read_status("billing-1234")["status"] == "READY"


# ── creating and reading a space ─────────────────────────────────────────


def test_visibility_is_private_without_asking_a_provider():
    with patch("httpx.get", side_effect=AssertionError("no provider must be called")):
        assert lookup_repo_visibility(URL, "sub-1") == "private"


def test_an_unlisted_repository_cannot_become_a_space():
    with pytest.raises(ServiceError) as err:
        lookup_repo_visibility(f"https://{HOST}/v1/repos/payroll", "sub-1")
    assert err.value.status_code == 400


def test_any_signed_in_user_may_create_from_a_listed_repository():
    ctx = SimpleNamespace(sub="sub-1", email="u@x.com")
    with (
        patch("src.api.gates.require_authorization", return_value=True),
        patch("src.authz.repo_access.require_authorization", return_value=True),
        patch("src.api.gates.validate_git_url", side_effect=lambda u: u),
        patch("src.api.gates.current_auth_context", return_value=ctx),
    ):
        assert gate_repo_read(MagicMock(), URL) == "private"


def _record():
    return {
        "space_id": "billing-1234",
        "git_url": URL,
        "visibility": "private",
        "provider": None,
        "created_by_sub": "sub-creator",
        "created_by": "creator@x.com",
    }


def test_only_the_creator_reads_and_writes_the_space():
    creator = SimpleNamespace(sub="sub-creator", email="creator@x.com")
    other = SimpleNamespace(sub="sub-other", email="other@x.com")
    with patch("src.authz.repo_access.require_authorization", return_value=True):
        repo_access.can_read(creator, _record())
        repo_access.can_write(creator, _record())
        with pytest.raises(ReadDenied):
            repo_access.can_read(other, _record())
        with pytest.raises((ReadDenied, WriteDenied)):
            repo_access.can_write(other, _record())
