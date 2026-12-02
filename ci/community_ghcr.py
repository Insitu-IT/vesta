#!/usr/bin/env python3
"""Mirror the verified OCI images from an official Vesta Community release."""

from dataclasses import dataclass
import hashlib
from http.client import IncompleteRead
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

# GitHub runs this controller in isolated mode, with the script directory omitted.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from community_assets import release_assets  # noqa: E402

REPOSITORY = "Insitu-IT/vesta"
REPOSITORY_ID = 1473450314
GITHUB = f"https://github.com/{REPOSITORY}"
RELEASE_API = f"https://api.github.com/repos/{REPOSITORY}/releases"
REGISTRY = "ghcr.io"
PACKAGE_ROOT = "insitu-it/vesta"
COMPONENTS = ("backend", "frontend", "agent")
TAG = re.compile(r"v(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}")
COMMIT = re.compile(r"[0-9a-f]{40}")
SHA256 = re.compile(r"[0-9a-f]{64}")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
CHECKSUM = re.compile(r"([0-9a-f]{64})  ([A-Za-z0-9][A-Za-z0-9._+-]*)")
LAYOUT_FILE = re.compile(
    r"(?:backend|frontend|agent)/(?:index\.json|oci-layout|blobs/sha256/[0-9a-f]{64})"
    r"|(?:backend|frontend|agent)\.digest"
)
IMAGE_MANIFESTS = {
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
}
KEYRING = Path(__file__).with_name("vesta-release-2026-01.gpg")
KEYRING_SHA256 = "a08d30a7c7dfee290f80f4847e6aebee7dbdd03f7bef7e6831c0a155c02d2ae9"
SIGNER = "3989A11C8142753E55C6884ED42BF190261357B1"
MAX_METADATA = 1024 * 1024
MAX_SOURCE = 128 * MAX_METADATA
MAX_KIT = 1024 * 1024 * 1024
MAX_EXPANDED_KIT = 2 * MAX_KIT
ASSET_HOSTS = {
    "release-assets.githubusercontent.com",
    "objects.githubusercontent.com",
}


class MirrorError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise MirrorError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def digest(data):
    return "sha256:" + sha(data)


def is_stable(release, tag):
    return (
        release.get("tag_name") == tag
        and release.get("draft") is False
        and release.get("prerelease") is False
        and isinstance(release.get("published_at"), str)
        and bool(release["published_at"])
        and type(release.get("id")) is int  # noqa: E721
        and release["id"] > 0
    )


def select_event(event, environment):
    repo = event["repository"]
    require(
        repo["id"] == REPOSITORY_ID
        and repo["full_name"].lower() == REPOSITORY.lower()
        and repo["private"] is False
        and repo["fork"] is False
        and repo["default_branch"] == "main",
        "Only the official public Vesta repository may publish Community images",
    )
    event_name = environment["GITHUB_EVENT_NAME"]
    revision = environment["GITHUB_SHA"]
    ref = environment["GITHUB_REF"]
    require(COMMIT.fullmatch(revision), "Invalid workflow commit")
    if event_name == "release":
        release = event["release"]
        tag = release["tag_name"]
        require(
            event["action"] == "published"
            and is_stable(release, tag)
            and ref == f"refs/tags/{tag}",
            "The workflow requires a published stable release event",
        )
        release_id = release["id"]
        tag_commit = revision
        verify_write = False
    elif event_name == "workflow_dispatch":
        require(ref == "refs/heads/main", "Dispatch the mirror from main")
        inputs = event["inputs"]
        tag = inputs["tag"]
        release_id = None
        tag_commit = None
        verify_write = inputs.get("verify_write") in ("true", True)
    else:
        raise MirrorError("Unrecognized publication event")
    require(isinstance(tag, str) and TAG.fullmatch(tag), "Expected a stable vX.Y.Z tag")
    return tag, release_id, tag_commit, verify_write


class ReleaseRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        previous = urlsplit(req.full_url)
        target = urlsplit(newurl)
        require(
            previous.hostname in {"github.com", *ASSET_HOSTS}
            and target.scheme == "https"
            and target.hostname in ASSET_HOSTS
            and target.netloc == target.hostname,
            "GitHub returned an unexpected release download redirect",
        )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_public(url):
    # Asset storage redirects carry short-lived URLs. Send no credentials, and
    # let callers report a fixed failure message rather than the underlying URL.
    opener = build_opener(ReleaseRedirect())
    return opener.open(
        Request(url, headers={"User-Agent": "Vesta-Community-GHCR/1"}), timeout=60
    )


class MetadataRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise MirrorError("GitHub release metadata redirects are not accepted")


def metadata_retry_delay(error, delay):
    headers = error.headers or {}
    limited = headers.get("X-RateLimit-Remaining") == "0"
    if error.code not in {404, 408, 429, 500, 502, 503, 504} and not (
        error.code == 403 and (limited or "Retry-After" in headers)
    ):
        return None
    try:
        if "Retry-After" in headers:
            delay = max(delay, int(headers["Retry-After"]))
        elif limited and "X-RateLimit-Reset" in headers:
            delay = max(delay, int(headers["X-RateLimit-Reset"]) - int(time.time()))
    except ValueError:
        return None
    return delay if delay <= 120 else None


def get_release(tag, release_id, token=None):
    # A published event already identifies its release, even if the tag lookup
    # has not propagated. Dispatch resolves the tag once, then rechecks by ID.
    require(
        isinstance(tag, str) and TAG.fullmatch(tag), "Expected a stable release tag"
    )
    require(
        release_id is None
        or (type(release_id) is int and release_id > 0),  # noqa: E721
        "Invalid release ID",
    )
    ref = f"tags/{tag}" if release_id is None else str(release_id)
    request = Request(
        f"{RELEASE_API}/{ref}",
        headers={
            "User-Agent": "Vesta-Community-GHCR/1",
            "Accept": "application/vnd.github+json",
        },
    )
    if token:
        request.add_unredirected_header("Authorization", "Bearer " + token)
    opener = build_opener(MetadataRedirect())
    for delay in (2, 5, None):
        try:
            with opener.open(request, timeout=60) as response:
                data = response.read(MAX_METADATA + 1)
            break
        except HTTPError as error:
            error.close()
            if delay is None or (delay := metadata_retry_delay(error, delay)) is None:
                raise
        except (URLError, TimeoutError, ConnectionError, IncompleteRead):
            if delay is None:
                raise
        time.sleep(delay)
    require(len(data) <= MAX_METADATA, "GitHub release metadata exceeds the size limit")
    release = json.loads(data)
    require(
        is_stable(release, tag) and (release_id is None or release_id == release["id"]),
        "The selected tag does not identify the official published stable release",
    )
    return release


@dataclass(frozen=True)
class Asset:
    name: str
    url: str
    size: int
    checksum: str


def select_assets(release, tag):
    kit_name = release_assets(tag[1:])["offline"]
    limits = {
        "SHA256SUMS": MAX_METADATA,
        "SHA256SUMS.asc": MAX_METADATA,
        kit_name: MAX_KIT,
    }
    result = {}
    for asset in release["assets"]:
        name = asset["name"]
        if name not in limits:
            continue
        url = f"{GITHUB}/releases/download/{tag}/{name}"
        size = asset["size"]
        checksum = asset.get("digest") or ""
        require(
            name not in result
            and asset["state"] == "uploaded"
            and asset["browser_download_url"] == url
            and type(size) is int  # noqa: E721
            and 0 < size <= limits[name]
            and DIGEST.fullmatch(checksum),
            f"Invalid release asset metadata for {name}",
        )
        result[name] = Asset(name, url, size, checksum)
    require(result.keys() == limits.keys(), "Missing signed kit or checksum assets")
    return result["SHA256SUMS"], result["SHA256SUMS.asc"], result[kit_name]


def download(asset, root):
    path = root / asset.name
    checksum = hashlib.sha256()
    size = 0
    with open_public(asset.url) as response, path.open("xb") as output:
        for block in iter(lambda: response.read(1024 * 1024), b""):
            size += len(block)
            require(
                size <= asset.size, f"Download exceeded expected size for {asset.name}"
            )
            checksum.update(block)
            output.write(block)
    require(
        size == asset.size and f"sha256:{checksum.hexdigest()}" == asset.checksum,
        f"Unexpected size or SHA-256 for {asset.name}",
    )
    return path


def verify_signature(checksums, signature, home):
    require(sha(KEYRING.read_bytes()) == KEYRING_SHA256, "Release keyring pin differs")
    result = subprocess.run(
        [
            "gpgv",
            "--homedir",
            str(home),
            "--keyring",
            str(KEYRING),
            "--status-fd",
            "1",
            str(signature),
            str(checksums),
        ],
        capture_output=True,
        timeout=30,
    )
    signatures = [
        line.split()
        for line in result.stdout.decode("ascii").splitlines()
        if line.startswith("[GNUPG:] VALIDSIG ")
    ]
    require(
        result.returncode == 0
        and len(signatures) == 1
        and len(signatures[0]) == 12
        and signatures[0][-1] == SIGNER
        and signatures[0][9] in {"8", "9", "10"},
        "SHA256SUMS requires a valid detached signature from the pinned Vesta signer",
    )


def verify_signed_kit_asset(checksums, kit):
    entries = {}
    for line in checksums.read_text(encoding="ascii").splitlines():
        match = CHECKSUM.fullmatch(line)
        require(match and match[2] not in entries, "Malformed signed SHA256SUMS")
        entries[match[2]] = f"sha256:{match[1]}"
    require(
        entries.get(kit.name) == kit.checksum,
        "Kit SHA-256 differs from the signed checksums",
    )


def git(repo, *args, data=None):
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        input=data,
        capture_output=True,
        timeout=90,
        env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        | {
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_SYSTEM": os.devnull,
            "GIT_NO_REPLACE_OBJECTS": "1",
            "GIT_TERMINAL_PROMPT": "0",
        },
    )
    require(result.returncode == 0, f"Could not verify release Git source ({args[0]})")
    return result.stdout


def source_tree_digest(repo, tag, expected_commit):
    commit = (
        git(repo, "rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}")
        .decode()
        .strip()
    )
    require(COMMIT.fullmatch(commit), "Release tag does not resolve to a Git commit")
    require(
        expected_commit in (None, commit),
        "Release event commit differs from official tag",
    )
    version = git(repo, "show", f"{commit}:.release-version").decode().strip()
    require(version == tag[1:], "Tagged source declares a different release version")

    # The signed kit binds the curated source inventory. Its source_revision is
    # the build rehearsal commit, which need not equal the published tag commit.
    entries = []
    for entry in git(repo, "ls-tree", "-rlz", "--full-tree", commit).split(b"\0")[:-1]:
        header, name = entry.decode().split("\t", 1)
        mode, kind, oid, size_text = header.split()
        require(
            kind == "blob" and mode in {"100644", "100755"} and COMMIT.fullmatch(oid),
            "Community tag contains an unexpected Git entry",
        )
        size = int(size_text)
        require(0 <= size <= 16 * MAX_METADATA, "Unexpected Community Git blob size")
        entries.append((name, mode, oid, size))
    require(
        0 < len(entries) <= 12_000 and sum(entry[3] for entry in entries) <= MAX_SOURCE,
        "Unexpected Community source inventory size",
    )

    # Read Git objects directly. No checkout, archive attributes, filters, or
    # release-supplied code can affect the bytes used for the digest.
    batch = git(
        repo,
        "cat-file",
        "--batch",
        data="".join(f"{oid}\n" for _, _, oid, _ in entries).encode(),
    )
    offset = 0
    inventory = []
    for name, mode, oid, size in entries:
        end = batch.index(b"\n", offset)
        found_oid, kind, size_text = batch[offset:end].decode().split()
        require(
            found_oid == oid and kind == "blob" and int(size_text) == size,
            "Unexpected Community Git blob",
        )
        offset = end + size + 2
        require(batch[offset - 1 : offset] == b"\n", "Truncated Community Git blob")
        contents = batch[end + 1 : offset - 1]
        inventory.append(
            {"path": name, "mode": mode, "bytes": size, "sha256": sha(contents)}
        )
    require(offset == len(batch), "Unexpected Community Git blob inventory")
    tree = (
        json.dumps(
            sorted(inventory, key=lambda item: item["path"]),
            sort_keys=True,
            ensure_ascii=True,
            separators=(",", ":"),
        )
        + "\n"
    )
    return commit, sha(tree.encode())


def extract_layouts(archive, root):
    selected = set()
    total = 0
    for index, member in enumerate(archive):
        name = member.name
        require(
            0 <= member.size
            and index < 4096
            and "\\" not in name
            and all(part not in {"", ".", ".."} for part in name.split("/"))
            and (member.isdir() or (member.isfile() and not member.issparse())),
            "Unsafe or excessive entries in the signed release kit",
        )
        total += member.size
        require(
            total <= MAX_EXPANDED_KIT,
            "Signed release kit exceeds its expanded size limit",
        )
        if member.isdir():
            continue
        if name != "manifest.json" and name != "images/manifest.json":
            if not name.startswith("images/"):
                continue
            require(
                LAYOUT_FILE.fullmatch(name.removeprefix("images/")),
                "Unexpected file in the signed OCI inventory",
            )
        require(name not in selected, "Duplicate path in the signed OCI inventory")
        selected.add(name)
        if "/blobs/" not in name:
            require(
                member.size <= MAX_METADATA,
                "Signed OCI metadata exceeds its size limit",
            )
        path = root / name
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with archive.extractfile(member) as source, path.open("xb") as destination:
            shutil.copyfileobj(source, destination)


def read_json(path):
    require(
        path.stat().st_size <= MAX_METADATA, "OCI JSON metadata exceeds its size limit"
    )
    return json.loads(path.read_bytes())


def verify_kit(archive, root, tag, tree):
    with tarfile.open(archive, "r|gz") as kit_archive:
        extract_layouts(kit_archive, root)
    manifest = read_json(root / "manifest.json")
    metadata = manifest["metadata"]
    images = metadata["images"]
    require(
        manifest["schema"] == "vnbui-portable-kit/1"
        and manifest["kind"] == "release"
        and metadata["edition"] == "community"
        and metadata["runtime_version"] == tag[1:]
        and metadata["delivery_profile"] == "customer-postgresql"
        and metadata["community_tree_sha256"] == tree
        and set(images) == set(COMPONENTS)
        and all(DIGEST.fullmatch(value) for value in images.values()),
        "Signed kit does not match the tagged Community three-image release",
    )
    for component, expected in images.items():
        layout = root / "images" / component
        index = read_json(layout / "index.json")
        descriptors = index["manifests"]
        require(
            index["schemaVersion"] == 2 and len(descriptors) == 1,
            f"Expected a single OCI image for {component}",
        )
        ref = descriptors[0]
        require(
            ref["digest"] == expected
            and ref["mediaType"] in IMAGE_MANIFESTS
            and ref.get("annotations", {}).get("org.opencontainers.image.ref.name")
            == "release"
            and not ref.get("urls"),
            f"Unexpected OCI release descriptor for {component}",
        )
        blobs = layout / "blobs/sha256"
        image = read_json(blobs / expected.removeprefix("sha256:"))
        config = image["config"]
        require(
            image["schemaVersion"] == 2
            and image.get("mediaType") in (None, ref["mediaType"]),
            f"Unexpected image manifest for {component}",
        )
        for descriptor in (config, *image["layers"]):
            require(
                DIGEST.fullmatch(descriptor["digest"])
                and not descriptor.get("urls")
                and "data" not in descriptor,
                f"Image {component} contains a non-local OCI descriptor",
            )
        platform = read_json(blobs / config["digest"].removeprefix("sha256:"))
        require(
            platform["os"] == "linux" and platform["architecture"] == "amd64",
            f"Unexpected platform for {component}",
        )
    # Reuse the public installer verifier from the checked-out workflow commit.
    # The kit's own Python and shell files were never extracted.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "packaging/okd"))
    from kit import verify_oci_inventory

    verify_oci_inventory(root / "images", images)
    return images


class Registry:
    def __init__(self, authfile, actor, token):
        self.authfile = authfile
        self.run(
            [
                "login",
                "--authfile",
                str(authfile),
                "--username",
                actor,
                "--password-stdin",
                REGISTRY,
            ],
            "GHCR login failed",
            input=(token + "\n").encode(),
        )
        authfile.chmod(0o600)

    def run(self, args, error, *, input=None, allow_missing=False, local_oci=False):
        result = subprocess.run(
            ["skopeo", "--command-timeout", "15m", *args],
            input=input,
            capture_output=True,
            timeout=910,
        )
        if result.returncode == 0:
            return result.stdout
        # GHCR reports this OCI error for an absent version in a known package.
        # Denials, connection errors and ambiguous 404s must fail closed.
        if allow_missing and re.search(
            rb"(?:reading|fetching) manifest [0-9.]+ in ghcr\.io/insitu-it/vesta/(?:backend|frontend|agent): "
            rb"manifest unknown(?:\b|$)",
            result.stderr,
            re.IGNORECASE,
        ):
            return None
        if local_oci and b"unsupported manifest MIME types" in result.stderr:
            error += ": Skopeo rejected the local manifest media type"
        raise MirrorError(error)

    def inspect(self, reference, *, allow_missing=False):
        local_oci = reference.startswith("oci:")
        auth = [] if local_oci else ["--authfile", str(self.authfile)]
        result = self.run(
            ["inspect", "--raw", *auth, reference],
            f"Could not read verified manifest at {reference}",
            allow_missing=allow_missing,
            local_oci=local_oci,
        )
        return None if result is None else digest(result)

    def copy(self, source, destination, expected):
        receipt = self.authfile.with_name("copied.digest")
        self.run(
            [
                "copy",
                "--all",
                "--preserve-digests",
                "--authfile",
                str(self.authfile),
                "--digestfile",
                str(receipt),
                source,
                destination,
            ],
            f"Could not write verified manifest to {destination}",
        )
        require(
            receipt.read_text().strip() == expected,
            "Skopeo reported a different copied digest",
        )
        receipt.unlink()


def promote(registry, root, tag, images, verify_write=False):
    version = tag[1:]
    targets = {}
    for component in COMPONENTS:
        expected = images[component]
        # The verified layout has one descriptor. Skopeo 1.13 rejects named
        # OCI references to Docker schema 2 manifests, even with this annotation.
        source = f"oci:{root / 'images' / component}"
        package = f"docker://{REGISTRY}/{PACKAGE_ROOT}/{component}"
        target = f"{package}:{version}"
        require(
            registry.inspect(source) == expected,
            f"Skopeo selected a different {component} image",
        )
        observed = registry.inspect(target, allow_missing=True)
        require(
            observed in (None, expected), f"Existing {target} has a different digest"
        )
        require(
            not verify_write or observed == expected,
            f"Write-access check requires an existing match for {target}",
        )
        targets[component] = source, package, target, observed

    for component, (source, package, target, observed) in targets.items():
        expected = images[component]
        if observed is None or verify_write:
            current = registry.inspect(target, allow_missing=True)
            require(
                current in (None, expected), f"Existing {target} has a different digest"
            )
            require(
                not verify_write or current == expected,
                f"Write-access check requires an existing match for {target}",
            )
            if current is None or verify_write:
                registry.copy(source, target, expected)
                print(f"Wrote {target.removeprefix('docker://')} {expected}")
        for reference in (target, f"{package}@{expected}"):
            require(
                registry.inspect(reference) == expected,
                f"Registry digest differs for {reference}",
            )
        print(f"Verified {target.removeprefix('docker://')} {expected}")


def main():
    stage = "Workflow event"
    try:
        token = os.environ.pop("VESTA_GHCR_TOKEN", "")
        require(bool(token), "The GitHub Actions registry token is required")
        event = read_json(Path(os.environ["GITHUB_EVENT_PATH"]))
        tag, release_id, expected_commit, verify_write = select_event(event, os.environ)
        stage = "Initial release metadata"
        release = get_release(tag, release_id, token)
        assets = select_assets(release, tag)
        with tempfile.TemporaryDirectory(prefix="vesta-ghcr-") as temporary:
            root = Path(temporary)
            checksums, signature, kit = assets
            stage = "Public checksum download"
            checksums = download(checksums, root)
            stage = "Public signature download"
            signature = download(signature, root)
            stage = "Signed checksum verification"
            verify_signature(checksums, signature, root)
            verify_signed_kit_asset(checksums, kit)
            stage = "Public tagged source"
            repo = root / "git"
            repo.mkdir()
            git(repo, "init", "--bare", "--template=")
            ref = f"refs/tags/{tag}"
            git(
                repo,
                "fetch",
                "--quiet",
                "--depth=1",
                "--no-tags",
                GITHUB + ".git",
                f"{ref}:{ref}",
            )
            commit, tree = source_tree_digest(repo, tag, expected_commit)
            stage = "Public offline kit download"
            archive = download(kit, root)
            stage = "Signed OCI verification"
            images = verify_kit(archive, root, tag, tree)
            stage = "Final release metadata"
            current = get_release(tag, release["id"], token)
            require(
                select_assets(current, tag) == assets,
                "Release assets changed during verification",
            )
            print(f"Verified signed Community kit for {tag} at {commit}")
            stage = "GHCR authentication"
            registry = Registry(root / "auth.json", os.environ["GITHUB_ACTOR"], token)
            stage = "GHCR publication"
            promote(registry, root, tag, images, verify_write)
    except MirrorError as error:
        # Controller validation errors already use safe messages.
        raise MirrorError(f"{stage}: {error}") from None
    except HTTPError as error:
        raise MirrorError(f"{stage} failed (HTTP {error.code})") from None
    except Exception as error:
        # Transport errors can include signed redirect URLs or response bodies.
        raise MirrorError(f"{stage} failed ({type(error).__name__})") from None


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except MirrorError as error:
        sys.exit(str(error))
