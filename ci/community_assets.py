"""Filenames used by the release builder, signed catalog and GHCR publisher."""


def release_assets(version):
    stem = f"vesta-community-{version}"
    if tuple(map(int, version.split("."))) < (6, 4, 0):
        return {
            "offline": f"{stem}-okd-amd64.tar.gz",
            "sources": f"{stem}-compliance.tar",
        }
    return {
        "online": f"{stem}-okd-online-amd64.tar.gz",
        "offline": f"{stem}-okd-offline-amd64.tar.gz",
        "notices": f"{stem}-licenses-and-sbom.tar.gz",
        "image_sources": f"{stem}-image-sources.tar.gz",
        "agent_sources": f"{stem}-agent-sources.tar.gz",
    }
