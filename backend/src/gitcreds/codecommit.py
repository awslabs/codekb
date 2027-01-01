"""Git credentials for AWS CodeCommit, signed with the server's AWS identity.

CodeCommit has no anonymous access and CodeKB saves no per-user token for it.
The server signs Git HTTPS requests with its own IAM credentials (SigV4), only
for the repositories listed in ``CODEKB_CODECOMMIT_REPO_ARNS``. A signature is
valid for 15 minutes and is never stored.
"""

from __future__ import annotations

import base64
import datetime
import re
from fnmatch import fnmatchcase
from urllib.parse import urlsplit

import botocore.session
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.exceptions import BotoCoreError

from ..core.config import get_config
from ..core.logging_utils import get_logger

logger = get_logger(__name__)

_HOST_RE = re.compile(r"git-codecommit(?:-fips)?\.([a-z]{2}(?:-[a-z]+)+-\d+)\.amazonaws\.com(?:\.cn)?")
_PATH_RE = re.compile(r"/v1/repos/([A-Za-z0-9._-]+)/?")
_ARN_RE = re.compile(r"arn:aws(?:-cn|-us-gov)?:codecommit:([a-z0-9-]+):\d{12}:([A-Za-z0-9._*-]+)")

_session = None


def region_of(git_url: str) -> str | None:
    """Region of a CodeCommit HTTPS clone URL, or ``None`` for any other URL."""
    try:
        parts = urlsplit((git_url or "").strip())
        host, port = parts.hostname or "", parts.port
    except ValueError:
        return None
    if parts.scheme.lower() != "https" or port not in (None, 443):
        return None
    match = _HOST_RE.fullmatch(host)
    return match.group(1) if match else None


def is_codecommit_url(git_url: str) -> bool:
    return region_of(git_url) is not None


def is_codecommit_host(git_url: str) -> bool:
    """True when ``git_url`` points at a CodeCommit Git host, over any protocol.

    ``region_of`` answers which URLs the app can sign. This answers which URLs no
    credential of the host may serve, an SSH key included.
    """
    try:
        host = urlsplit((git_url or "").strip()).hostname or ""
    except ValueError:
        return False
    return _HOST_RE.fullmatch(host) is not None


def _repository_of(git_url: str) -> str | None:
    """Name of the repository a CodeCommit URL asks for, or ``None``.

    The signature covers the host and path CodeCommit receives, so only URLs
    that arrive unchanged count: a lower-case host and the repository path, with
    no query or fragment.
    """
    if region_of(git_url) is None or "?" in git_url or "#" in git_url:
        return None
    parts = urlsplit(git_url.strip())
    host = parts.netloc.rsplit("@", 1)[-1]
    if host != host.lower():
        return None
    match = _PATH_RE.fullmatch(parts.path)
    return match.group(1) if match else None


def is_listed(git_url: str) -> bool:
    """True when ``git_url`` names a repository in ``CODEKB_CODECOMMIT_REPO_ARNS``.

    Only these are signed for. An empty or malformed list allows nothing. A URL
    carries no account, so the ARNs must be in the server role's own account.
    """
    name = _repository_of(git_url)
    if name is None:
        return False
    region = region_of(git_url)
    # The China partition has its own domain.
    china = (urlsplit(git_url.strip()).hostname or "").endswith(".com.cn")
    listed = str(get_config("gitcreds.codecommit_repo_arns", "") or "")
    for arn in listed.replace(",", " ").split():
        match = _ARN_RE.fullmatch(arn)
        if (
            match
            and arn.startswith("arn:aws-cn:") == china
            and match.group(1) == region
            and fnmatchcase(name, match.group(2))
        ):
            return True
    return False


def _server_credentials():
    global _session
    try:
        if _session is None:
            _session = botocore.session.get_session()
        credentials = _session.get_credentials()
        return credentials.get_frozen_credentials() if credentials else None
    except BotoCoreError as e:
        logger.warning(f"Could not load AWS credentials for CodeCommit: {type(e).__name__}")
        return None


def authorization_header(git_url: str, now: datetime.datetime | None = None) -> str | None:
    """A freshly signed ``Authorization`` header for ``git_url``, or ``None``.

    ``None`` when the repository is not listed, the URL carries its own
    credentials, or the server has none. Git then runs unsigned and reports its
    own authentication error.
    """
    if not is_listed(git_url):
        return None
    parts = urlsplit(git_url.strip())
    if "@" in parts.netloc:
        return None
    credentials = _server_credentials()
    if credentials is None:
        return None

    host = parts.hostname
    path = f"/v1/repos/{_repository_of(git_url)}"  # without a trailing slash
    stamp = (now or datetime.datetime.now(datetime.timezone.utc)).strftime("%Y%m%dT%H%M%S")
    request = AWSRequest(method="GIT", url=f"https://{host}{path}")
    request.context["timestamp"] = stamp
    canonical_request = f"GIT\n{path}\n\nhost:{host}\n\nhost\n"
    signer = SigV4Auth(credentials, "codecommit", region_of(git_url))
    signature = signer.signature(signer.string_to_sign(request, canonical_request), request)

    user = credentials.access_key
    if credentials.token:
        user = f"{user}%{credentials.token}"
    basic = base64.b64encode(f"{user}:{stamp}Z{signature}".encode()).decode()
    return f"Authorization: Basic {basic}"
